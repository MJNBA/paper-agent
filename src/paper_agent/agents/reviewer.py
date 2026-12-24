"""Reviewer role: verify every conclusion's citation actually supports it.

Two layers: mechanical locatability precheck (kills fabricated evidence for
free) + LLM semantic judgment (DeepSeek default, temp=0, JSON, batched per
paper). The prompt explicitly judges entailment AND claim_type fit so that
``text == quote`` (extractive text) is not a tautological free pass: wrong
category, incoherent fragments, and unresolved pronouns must still be flagged.
Without a key or on LLM failure it degrades to mechanical-only and records
``semantic_checked=False`` — never claims semantic verification it did not do.
Missing/invalid per-item LLM verdicts also set ``semantic_checked=False``.
The Reviewer only judges; filtering/demotion happens in graph.py (it never
rewrites claim text).
"""

from __future__ import annotations

import json
import time

from pydantic import BaseModel, Field

from .. import __version__
from ..config import (
    Limits,
    LLMConfig,
    load_limits,
    load_llm_config,
    load_service_options,
)
from ..llm_runtime import CircuitBreaker, call_chat_completion
from ..tools.gate import normalize_text
from ..tools.parse import ParseResult
from ..tools.schemas import Claim, ToolError, Verdict

_SYS_PROMPT = (
    "You are a strict citation reviewer. For each item, decide whether the VERBATIM quote "
    "supports the claim text AND its stated claim_type. "
    'Return ONLY a JSON object {"verdicts": [{"claim_id": ..., "verdict": "supported|unsupported|insufficient_evidence", '
    '"reason": ..., "action": "pass|revise|drop"}]}. '
    "Rules: "
    "(1) supported->pass when the quote fully entails the claim; faithful paraphrases ARE supported "
    "and claim text does NOT need to be identical to quote. Do not require lexical overlap alone: judge meaning. "
    "(2) unsupported->revise when claim text adds numbers, percentages, dataset names, margins, universal scope "
    "(all/every/always/completely/guarantees/perfectly), stronger causality, or conclusions not stated in quote; "
    "or when quote is about a different method, dataset, training detail, or topic than the claim. "
    "(3) Check claim_type category fit: contribution=authors' own proposed novelty (not generic field background); "
    "method=the paper's own mechanism/procedure (not prior-work methods or LLM background flaws); "
    "dataset=dataset/benchmark names or data-scale facts (BM25/HNSW index construction is not a dataset); "
    "metric=empirical evaluation result/comparison (mere motivation words like 'improve' are not metrics); "
    "limitation=explicit drawback/failure (not a solution). "
    "If quote does not express the stated claim_type, mark unsupported+revise and mention category mismatch. "
    "(4) Even if claim equals quote verbatim, do NOT auto-pass garbled/incomplete fragments, spliced page headers, "
    "or claims whose subject is an unidentifiable pronoun ('it'/'they') that cannot be resolved from the claim text; "
    "mark those insufficient_evidence+revise with a concrete reason. "
    "(5) Fabricated quote->drop. Every verdict needs a short concrete reason."
)
_VALID_VERDICTS = {"supported", "unsupported", "insufficient_evidence"}
_VALID_ACTIONS = {"pass", "revise", "drop"}


class ReviewResult(BaseModel):
    verdicts: list[Verdict] = Field(default_factory=list)
    llm_usage: dict | None = None
    llm_error: ToolError | None = None
    llm_attempts: int = 0


class Reviewer:
    def __init__(
        self,
        llm_config: LLMConfig | None = None,
        llm_client=None,
        limits: Limits | None = None,
        *,
        circuit_breaker: CircuitBreaker | None = None,
        llm_cache=None,
        runtime_options=None,
        sleep=time.sleep,
        jitter=None,
    ):
        self.config = llm_config if llm_config is not None else load_llm_config()
        self.limits = limits or load_limits()
        self._client = llm_client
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
                max_retries=0,  # bounded retries handled explicitly, never nested
            )
        return self._client

    def _mech_verdict(self, c: Claim, round: int, ok: bool, reason: str) -> Verdict:
        return Verdict(
            claim_id=c.claim_id,
            verdict="supported" if ok else "unsupported",
            reason=reason,
            action="pass" if ok else "drop",
            reviewer=f"reviewer-mech@v{__version__}",
            semantic_checked=False,
            round=round,
        )

    def review(
        self,
        claims: list[Claim],
        parsed_map: dict[str, ParseResult],
        round: int = 0,
    ) -> ReviewResult:
        verdicts: list[Verdict] = []
        mechanical_pass: list[Claim] = []
        norm_maps = {
            pid: {pg.page: normalize_text(pg.text) for pg in parsed.pages}
            for pid, parsed in parsed_map.items()
        }
        for c in claims:
            pages = norm_maps.get(c.paper_id, {})
            quote = normalize_text(c.evidence.quote)
            if c.evidence.page in pages and quote in pages[c.evidence.page]:
                mechanical_pass.append(c)
            else:
                verdicts.append(self._mech_verdict(
                    c, round, ok=False, reason="quote_not_in_pdf: quote not found on claimed page"
                ))
        if not mechanical_pass:
            return ReviewResult(verdicts=verdicts, llm_attempts=0)
        if not self.config.enabled:
            for c in mechanical_pass:
                verdicts.append(self._mech_verdict(
                    c, round, ok=True,
                    reason="mechanical-only: quote locatable; semantic support unverified (no LLM key)",
                ))
            return ReviewResult(verdicts=verdicts, llm_attempts=0)

        by_paper: dict[str, list[Claim]] = {}
        for c in mechanical_pass:
            by_paper.setdefault(c.paper_id, []).append(c)
        batch_size = max(1, self.limits.reviewer_batch_size)
        tasks: list[list[Claim]] = []
        for pid, cs in by_paper.items():
            for start in range(0, len(cs), batch_size):
                tasks.append(cs[start:start + batch_size])

        # Warm client once on main thread so lazy construction has no race.
        client = self._get_client()
        model_name = self.config.model
        temp = self.config.temperature
        max_tokens = self.config.max_tokens
        rev_tag = f"reviewer-llm:{model_name}@v{__version__}"

        ropts = self.runtime_options or load_service_options()

        def run_batch(batch: list[Claim]) -> tuple[list[Verdict], dict, ToolError | None]:
            payload = [
                {"claim_id": c.claim_id, "claim_type": c.claim_type,
                 "claim": c.text, "quote": c.evidence.quote,
                 "page": c.evidence.page, "section": c.evidence.section}
                for c in batch
            ]
            outcome = call_chat_completion(
                client,
                model=model_name,
                messages=[
                    {"role": "system", "content": _SYS_PROMPT},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                ],
                temperature=temp,
                max_tokens=max_tokens,
                response_format={"type": "json_object"},
                timeout_s=self.limits.llm_timeout_s,
                max_retries=ropts.llm_max_retries,
                circuit_breaker=self.circuit_breaker,
                cache=self.llm_cache,
                cache_namespace="review",
                sleep=self._sleep,
                jitter=self._jitter,
            )
            if outcome.circuit_rejected or outcome.error is not None:
                empty_usage = {
                    "total_tokens": 0, "prompt_tokens": 0, "completion_tokens": 0,
                    "calls": outcome.calls, "attempts": outcome.attempts,
                    "cache_hits": 1 if outcome.cache_hit else 0,
                }
                if outcome.circuit_rejected:
                    err = ToolError(
                        type="rate_limited",
                        message=(
                            f"circuit breaker {outcome.circuit_state} rejected LLM request "
                            "locally without HTTP (protecting endpoint/account)"
                        ),
                        retryable=True,
                        attempts=outcome.attempts,
                    )
                    return (
                        [self._mech_verdict(c, round, True, "mechanical-only: quote locatable; semantic unverified (LLM circuit breaker open)")
                         for c in batch],
                        empty_usage, err,
                    )
                err = ToolError(
                    type="llm_error",
                    message=f"reviewer LLM failed: {outcome.error}",
                    retryable=True,
                    attempts=outcome.attempts,
                )
                return (
                    [self._mech_verdict(c, round, True, "mechanical-only: quote locatable; semantic unverified (LLM call failure)")
                     for c in batch],
                    empty_usage, err,
                )
            ud = outcome.usage or {}
            u = {
                "total_tokens": ud.get("total_tokens", 0) or 0,
                "prompt_tokens": ud.get("prompt_tokens", 0) or 0,
                "completion_tokens": ud.get("completion_tokens", 0) or 0,
                "calls": outcome.calls,
                "attempts": outcome.attempts,
                "cache_hits": 1 if outcome.cache_hit else 0,
            }
            content = outcome.content
            if not content or not content.strip():
                err = ToolError(type="llm_error",
                                message="reviewer LLM returned empty content (reasoning may exhaust max_tokens)")
                return (
                    [self._mech_verdict(c, round, True, "mechanical-only: quote locatable; semantic unverified (empty LLM content)")
                     for c in batch],
                    u, err,
                )
            try:
                data = json.loads(content)
                raw = {v.get("claim_id"): v for v in data.get("verdicts", []) if isinstance(v, dict)}
            except Exception:
                err = ToolError(type="llm_error", message="reviewer LLM returned invalid JSON")
                return (
                    [self._mech_verdict(c, round, True, "mechanical-only: quote locatable; semantic unverified (invalid LLM JSON)")
                     for c in batch],
                    u, err,
                )
            out: list[Verdict] = []
            for c in batch:
                rv = raw.get(c.claim_id)
                if rv is None:
                    out.append(Verdict(
                        claim_id=c.claim_id, verdict="insufficient_evidence",
                        reason="no verdict returned by reviewer LLM (semantic_checked=False)", action="revise",
                        reviewer=rev_tag, semantic_checked=False, round=round,
                    ))
                    continue
                raw_verdict, raw_action = rv.get("verdict"), rv.get("action")
                valid_pair = raw_verdict in _VALID_VERDICTS and raw_action in _VALID_ACTIONS
                verdict = raw_verdict if valid_pair else "insufficient_evidence"
                action = raw_action if valid_pair else "revise"
                reason = str(rv.get("reason") or "no reason given")
                if verdict != "supported" and action == "pass":
                    action = "revise"
                    reason += " [normalized: non-supported verdict cannot pass]"
                out.append(Verdict(
                    claim_id=c.claim_id, verdict=verdict, reason=reason, action=action,
                    reviewer=rev_tag, semantic_checked=valid_pair, round=round,
                ))
            return out, u, None

        workers = max(1, int(getattr(self.limits, "reviewer_concurrency", 4)))
        if workers == 1 or len(tasks) == 1:
            batch_results = [run_batch(b) for b in tasks]
        else:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=min(workers, len(tasks))) as pool:
                batch_results = list(pool.map(run_batch, tasks))

        total_tokens = sum(u["total_tokens"] for _, u, _ in batch_results)
        prompt_tokens = sum(u["prompt_tokens"] for _, u, _ in batch_results)
        completion_tokens = sum(u["completion_tokens"] for _, u, _ in batch_results)
        calls = sum(u["calls"] for _, u, _ in batch_results)
        attempts = sum(u["attempts"] for _, u, _ in batch_results)
        cache_hits = sum(u.get("cache_hits", 0) for _, u, _ in batch_results)
        llm_error: ToolError | None = None
        for vs, _, err in batch_results:
            verdicts.extend(vs)
            if err is not None and llm_error is None:
                llm_error = err

        return ReviewResult(
            verdicts=verdicts,
            llm_usage={
                "total_tokens": total_tokens,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "calls": calls,
                "attempts": attempts,
                "cache_hits": cache_hits,
            },
            llm_error=llm_error,
            llm_attempts=attempts,
        )
