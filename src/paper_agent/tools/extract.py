"""Hybrid claim extraction: rules baseline + LLM gap-filling.

User-approved design (docs/plans/m2.md §4): rules extract first; the LLM only
fills claim-type gaps, must return verbatim quotes, temperature=0. Without a
key or on LLM failure the pipeline degrades to rules-only and records why.
The ingestion gate (tools/gate.py) validates every candidate mechanically.
"""

from __future__ import annotations

import json
import re
import time

from pydantic import BaseModel, Field

from ..config import Limits, LLMConfig, load_limits, load_llm_config
from .parse import ParseResult
from .schemas import ClaimCandidate, ToolError

CLAIM_TYPES = ("contribution", "method", "dataset", "metric", "limitation")

_RULE_PATTERNS = {
    "contribution": re.compile(
        r"\b(we propose|we present|we introduce|we develop|our (?:main |key )?contributions?|novel)\b",
        re.I,
    ),
    "method": re.compile(
        r"\b(we use|we employ|we adopt|our (?:method|approach|framework)|based on|leverages?)\b",
        re.I,
    ),
    "dataset": re.compile(
        r"\b(datasets?|benchmarks?|corpus|corpora|we evaluate on|experiments on)\b", re.I
    ),
    "metric": re.compile(
        r"\b(accuracy|f1|precision|recall|bleu|rouge|outperforms?|achieves?|achieved|improves?|improved|\d+(?:\.\d+)?\s*%)\b",
        re.I,
    ),
    "limitation": re.compile(
        r"\b(limitations?|future work|fails? to|failed to|does not|restricted to|assumes?|assumption)\b",
        re.I,
    ),
}

_SYS_PROMPT = (
    "You extract scientific claims from paper text. Return ONLY a JSON object "
    '{"claims": [{"claim_type": ..., "text": ..., "quote": ..., "page": ..., "section": ...}]}. '
    "Rules: claim_type must be one of contribution/method/dataset/metric/limitation; "
    "quote MUST be copied VERBATIM from the provided [page N] text (max 200 chars); "
    "page MUST be the number of the page where the quote actually appears; "
    "text is a one-sentence paraphrase of the claim; never invent content."
)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", _norm(text)) if s]


def _trim_words(s: str, limit: int) -> str:
    if len(s) <= limit:
        return s
    cut = s[:limit]
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,;:")


def extract_rules(
    parsed: ParseResult, paper_id: str, url: str, limits: Limits | None = None
) -> list[ClaimCandidate]:
    """Deterministic baseline: pattern sentences, quotes are exact substrings."""
    limits = limits or load_limits()
    out: list[ClaimCandidate] = []
    per_type = {t: 0 for t in CLAIM_TYPES}
    seen: set[tuple[str, str]] = set()
    for pg in parsed.pages:
        for sent in _sentences(pg.text):
            if len(sent) < 30:
                continue
            for ctype, pat in _RULE_PATTERNS.items():
                if per_type[ctype] >= 3:
                    continue
                if not pat.search(sent):
                    continue
                quote = _trim_words(sent, limits.quote_max_chars)
                if len(quote) < limits.quote_min_chars:
                    continue
                key = (ctype, quote)
                if key in seen:
                    continue
                seen.add(key)
                per_type[ctype] += 1
                out.append(
                    ClaimCandidate(
                        paper_id=paper_id,
                        claim_type=ctype,
                        text=quote,  # extractive: never assert beyond the quote (Reviewer finding 2026-12-23)
                        quote=quote,
                        page=pg.page,
                        section=parsed.page_sections.get(pg.page),
                        provenance="rule",
                        url=url,
                    )
                )
                if len(out) >= limits.max_claims_per_paper:
                    return out
    return out


class LLMExtractor:
    """Gap-filling extractor over any OpenAI-compatible endpoint (DeepSeek default)."""

    def __init__(
        self,
        config: LLMConfig,
        client=None,
        limits: Limits | None = None,
        *,
        circuit_breaker=None,
        llm_cache=None,
        runtime_options=None,
        sleep=time.sleep,
        jitter=None,
    ):
        from ..llm_runtime import CircuitBreaker

        self.config = config
        self.limits = limits or load_limits()
        self._client = client
        self.circuit_breaker = circuit_breaker or CircuitBreaker(
            failure_threshold=self.limits.llm_circuit_failure_threshold,
            cooldown_s=self.limits.llm_circuit_cooldown_s,
        )
        self.llm_cache = llm_cache
        self.runtime_options = runtime_options
        self._sleep = sleep
        self._jitter = jitter

    def _get_client(self):
        if self._client is None:
            from openai import OpenAI

            self._client = OpenAI(
                api_key=self.config.api_key,
                base_url=self.config.base_url,
                timeout=self.limits.llm_timeout_s,
                max_retries=0,  # retries handled explicitly by call_chat_completion
            )
        return self._client

    def extract(
        self,
        parsed: ParseResult,
        paper_id: str,
        url: str,
        existing: list[ClaimCandidate],
    ) -> tuple[list[ClaimCandidate], dict | None, ToolError | None]:
        if not self.config.enabled:
            return [], None, None
        covered = {c.claim_type for c in existing}
        missing = [t for t in CLAIM_TYPES if t not in covered]
        if not missing:
            return [], None, None  # no gaps: save budget
        selected: list = []
        seen_pages: set[int] = set()
        for pg in parsed.pages[:6] + parsed.pages[-2:]:
            if pg.page not in seen_pages:
                seen_pages.add(pg.page)
                selected.append(pg)
        context = "\n\n".join(f"[page {pg.page}]\n{_norm(pg.text)}" for pg in selected)
        context = context[: self.limits.llm_input_max_chars]
        user_prompt = (
            f"Missing claim types to extract: {', '.join(missing)}.\n"
            f"Paper text follows. Extract up to 6 claims of the missing types only.\n\n{context}"
        )
        from ..config import load_service_options
        from ..llm_runtime import call_chat_completion

        ropts = self.runtime_options or load_service_options()
        messages = [
            {"role": "system", "content": _SYS_PROMPT},
            {"role": "user", "content": user_prompt},
        ]
        try:
            client = self._get_client()
        except Exception as exc:
            return [], None, ToolError(
                type="llm_error",
                message=f"LLM client init failed: {type(exc).__name__}: {exc}",
                retryable=False,
            )
        outcome = call_chat_completion(
            client,
            model=self.config.model,
            messages=messages,
            temperature=self.config.temperature,
            max_tokens=self.config.max_tokens,
            response_format={"type": "json_object"},
            timeout_s=self.limits.llm_timeout_s,
            max_retries=ropts.llm_max_retries,
            circuit_breaker=self.circuit_breaker,
            cache=self.llm_cache,
            cache_namespace="extract",
            sleep=self._sleep,
            jitter=self._jitter,
        )
        if outcome.error is not None or outcome.circuit_rejected:
            exc = outcome.error
            err_type = "rate_limited" if outcome.circuit_rejected else "llm_error"
            msg = (
                f"circuit breaker rejected LLM request locally: {exc}"
                if outcome.circuit_rejected
                else f"LLM call failed: {type(exc).__name__}: {exc}"
            )
            return [], None, ToolError(
                type=err_type,
                message=msg,
                retryable=True,
                attempts=outcome.attempts,
            )
        usage_dict = outcome.usage
        content = outcome.content
        try:
            if not content or not content.strip():
                return [], usage_dict, ToolError(
                    type="llm_error",
                    message=(
                        f"LLM returned empty content (finish_reason={outcome.finish_reason}); "
                        "reasoning may have exhausted max_tokens — raise max_tokens"
                    ),
                )
            data = json.loads(content)
            raw_claims = data.get("claims", [])
            if not isinstance(raw_claims, list):
                raise ValueError("'claims' is not a list")
        except Exception as exc:
            return [], usage_dict, ToolError(
                type="llm_error", message=f"LLM returned invalid JSON: {exc}"
            )
        out: list[ClaimCandidate] = []
        for rc in raw_claims[: self.limits.max_claims_per_paper]:
            if not isinstance(rc, dict):
                continue
            try:
                out.append(
                    ClaimCandidate(
                        paper_id=paper_id,
                        claim_type=str(rc.get("claim_type", "")),
                        text=str(rc.get("text", "")),
                        quote=str(rc.get("quote", "")),
                        page=int(rc.get("page", 0)),
                        section=str(rc["section"]) if rc.get("section") else None,
                        provenance="llm",
                        url=url,
                        model=self.config.model,
                    )
                )
            except Exception:
                continue  # malformed item skipped; gate validates the rest
        return out, usage_dict, None


class ExtractResult(BaseModel):
    candidates: list[ClaimCandidate] = Field(default_factory=list)
    llm_enabled: bool = False
    llm_usage: dict | None = None
    llm_error: ToolError | None = None
    llm_calls: int = 0


def extract_claims(
    parsed: ParseResult,
    paper_id: str,
    url: str,
    limits: Limits | None = None,
    llm_config: LLMConfig | None = None,
    llm_client=None,
    *,
    circuit_breaker=None,
    llm_cache=None,
    runtime_options=None,
) -> ExtractResult:
    """Rules first, LLM fills gaps; degradation is explicit, never silent."""
    limits = limits or load_limits()
    llm_config = llm_config if llm_config is not None else load_llm_config()
    rules = extract_rules(parsed, paper_id, url, limits)
    res = ExtractResult(candidates=list(rules), llm_enabled=llm_config.enabled)
    if llm_config.enabled:
        extractor = LLMExtractor(
            llm_config,
            client=llm_client,
            limits=limits,
            circuit_breaker=circuit_breaker,
            llm_cache=llm_cache,
            runtime_options=runtime_options,
        )
        cands, usage, err = extractor.extract(parsed, paper_id, url, existing=rules)
        res.llm_usage = usage
        res.llm_error = err
        res.llm_calls = 1 if (usage is not None or err is not None) else 0
        res.candidates.extend(cands)
    return res