"""Reviewer role: verify every conclusion's citation actually supports it.

Two layers: mechanical locatability precheck (kills fabricated evidence for
free) + LLM semantic judgment (DeepSeek default, temp=0, JSON, one batched
call per paper). Without a key or on LLM failure it degrades to mechanical-only
and says so explicitly — never claims semantic verification it did not do.
The Reviewer only judges and rejects; it never rewrites the review (manual §3.2).
"""

from __future__ import annotations

import json

from pydantic import BaseModel, Field

from .. import __version__
from ..config import Limits, LLMConfig, load_limits, load_llm_config
from ..tools.gate import normalize_text
from ..tools.parse import ParseResult
from ..tools.schemas import Claim, ToolError, Verdict

_SYS_PROMPT = (
    "You are a strict citation reviewer. For each claim, decide whether the VERBATIM quote "
    "really supports the claim text. Return ONLY a JSON object "
    '{"verdicts": [{"claim_id": ..., "verdict": "supported|unsupported|insufficient_evidence", '
    '"reason": ..., "action": "pass|revise|drop"}]}. '
    "Rules: supported->pass; quote about a different topic or overstated claim->unsupported+revise; "
    "quote too weak to judge->insufficient_evidence+revise; fabricated quote->drop. "
    "Every verdict needs a concrete reason."
)
_VALID_VERDICTS = {"supported", "unsupported", "insufficient_evidence"}
_VALID_ACTIONS = {"pass", "revise", "drop"}


class ReviewResult(BaseModel):
    verdicts: list[Verdict] = Field(default_factory=list)
    llm_usage: dict | None = None
    llm_error: ToolError | None = None


class Reviewer:
    def __init__(
        self,
        llm_config: LLMConfig | None = None,
        llm_client=None,
        limits: Limits | None = None,
    ):
        self.config = llm_config if llm_config is not None else load_llm_config()
        self.limits = limits or load_limits()
        self._client = llm_client

    def _get_client(self):
        if self._client is None:
            from openai import OpenAI

            self._client = OpenAI(api_key=self.config.api_key, base_url=self.config.base_url)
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
            return ReviewResult(verdicts=verdicts)
        if not self.config.enabled:
            for c in mechanical_pass:
                verdicts.append(self._mech_verdict(
                    c, round, ok=True,
                    reason="mechanical-only: quote locatable; semantic support unverified (no LLM key)",
                ))
            return ReviewResult(verdicts=verdicts)

        by_paper: dict[str, list[Claim]] = {}
        for c in mechanical_pass:
            by_paper.setdefault(c.paper_id, []).append(c)
        total_tokens = 0
        calls = 0
        llm_error: ToolError | None = None
        batch_size = max(1, self.limits.reviewer_batch_size)

        def mech_fallback(batch: list[Claim], why: str) -> None:
            for c in batch:
                verdicts.append(self._mech_verdict(
                    c, round, ok=True,
                    reason=f"mechanical-only: quote locatable; semantic unverified ({why})",
                ))

        for pid, cs in by_paper.items():
            for start in range(0, len(cs), batch_size):
                batch = cs[start:start + batch_size]
                payload = [
                    {"claim_id": c.claim_id, "claim": c.text, "quote": c.evidence.quote,
                     "page": c.evidence.page, "section": c.evidence.section}
                    for c in batch
                ]
                try:
                    client = self._get_client()
                    resp = client.chat.completions.create(
                        model=self.config.model,
                        messages=[
                            {"role": "system", "content": _SYS_PROMPT},
                            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                        ],
                        temperature=self.config.temperature,
                        max_tokens=self.config.max_tokens,
                        response_format={"type": "json_object"},
                    )
                except Exception as exc:
                    llm_error = ToolError(type="llm_error", message=f"reviewer LLM failed: {exc}", retryable=True)
                    mech_fallback(batch, "LLM call failure")
                    continue
                usage = getattr(resp, "usage", None)
                ud = usage.model_dump() if hasattr(usage, "model_dump") else (usage if isinstance(usage, dict) else {})
                total_tokens += ud.get("total_tokens", 0) or 0
                calls += 1
                content = resp.choices[0].message.content
                if not content or not content.strip():
                    llm_error = ToolError(
                        type="llm_error",
                        message="reviewer LLM returned empty content (reasoning may exhaust max_tokens)",
                    )
                    mech_fallback(batch, "empty LLM content")
                    continue
                try:
                    data = json.loads(content)
                    raw = {v.get("claim_id"): v for v in data.get("verdicts", []) if isinstance(v, dict)}
                except Exception:
                    llm_error = ToolError(type="llm_error", message="reviewer LLM returned invalid JSON")
                    mech_fallback(batch, "invalid LLM JSON")
                    continue
                for c in batch:
                    rv = raw.get(c.claim_id)
                    if rv is None:
                        verdicts.append(Verdict(
                            claim_id=c.claim_id, verdict="insufficient_evidence",
                            reason="no verdict returned by reviewer LLM", action="revise",
                            reviewer=f"reviewer-llm:{self.config.model}@v{__version__}",
                            semantic_checked=True, round=round,
                        ))
                        continue
                    verdict = rv.get("verdict")
                    action = rv.get("action")
                    if verdict not in _VALID_VERDICTS or action not in _VALID_ACTIONS:
                        verdict, action = "insufficient_evidence", "revise"
                    verdicts.append(Verdict(
                        claim_id=c.claim_id, verdict=verdict,
                        reason=str(rv.get("reason") or "no reason given"), action=action,
                        reviewer=f"reviewer-llm:{self.config.model}@v{__version__}",
                        semantic_checked=True, round=round,
                    ))
        return ReviewResult(
            verdicts=verdicts,
            llm_usage={"total_tokens": total_tokens, "calls": calls} if calls else None,
            llm_error=llm_error,
        )