"""Unified ingestion gate: mechanical evidence validation (docs/plans/m2.md §4.2).

Six checks: schema, quote-substring existence (with page correction), quote
length, section consistency, confidence policy, cross-source dedup/merge.
Kills FABRICATED EVIDENCE; semantic support (cherry-picked but real quotes)
is M3 Reviewer's job — never claim this gate alone means zero hallucination.
Rejected candidates are kept for audit, never silently dropped.
"""

from __future__ import annotations

import difflib
import hashlib
import re

from .. import __version__
from ..config import Limits, load_limits
from .parse import ParseResult
from .schemas import Claim, ClaimCandidate, ClaimEvidence, GateOutput, RejectedClaim

CLAIM_TYPES = {"contribution", "method", "dataset", "metric", "limitation"}


def normalize_text(s: str) -> str:
    """Whitespace-only normalization, applied identically on both sides."""
    return re.sub(r"\s+", " ", s).strip()


def _trim_words(s: str, limit: int) -> str:
    if len(s) <= limit:
        return s
    cut = s[:limit]
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,;:")


def apply_gate(
    candidates: list[ClaimCandidate], parsed: ParseResult, limits: Limits | None = None
) -> GateOutput:
    limits = limits or load_limits()
    out = GateOutput()
    norm_pages = {pg.page: normalize_text(pg.text) for pg in parsed.pages}
    by_id: dict[str, Claim] = {}

    for idx, cand in enumerate(candidates):
        # 1. schema
        if cand.claim_type not in CLAIM_TYPES or not cand.text.strip() or not cand.quote.strip():
            out.rejected.append(RejectedClaim(candidate=cand, reason="invalid_schema"))
            continue
        quote = normalize_text(cand.quote)
        # 3. length (rules may be trimmed at word boundary; LLM overlong is rejected)
        if len(quote) > limits.quote_max_chars:
            if cand.provenance == "rule":
                quote = _trim_words(quote, limits.quote_max_chars)
            else:
                out.rejected.append(RejectedClaim(candidate=cand, reason="quote_too_long"))
                continue
        if len(quote) < limits.quote_min_chars:
            out.rejected.append(RejectedClaim(candidate=cand, reason="quote_too_short"))
            continue
        # 2. quote must exist verbatim (normalized) on the claimed page
        page = cand.page
        if not (page in norm_pages and quote in norm_pages[page]):
            found = [p for p, t in norm_pages.items() if quote in t]
            if not found:
                out.rejected.append(RejectedClaim(candidate=cand, reason="quote_not_in_pdf"))
                continue
            new_page = found[0]
            out.corrections.append({"index": idx, "field": "page", "from": page, "to": new_page})
            page = new_page
        # 4. section consistency (correct from the page->section map)
        section = parsed.page_sections.get(page)
        if cand.section != section:
            out.corrections.append(
                {"index": idx, "field": "section", "from": cand.section, "to": section}
            )
        # 5. confidence policy + provenance
        if cand.provenance == "rule":
            confidence = "high"
            extracted_by = f"reader-rules@v{__version__}"
        else:
            confidence = "medium"
            extracted_by = (
                f"reader-llm:{cand.model}@v{__version__}"
                if cand.model
                else f"reader-llm@v{__version__}"
            )
        claim_id = "c-" + hashlib.sha1(
            f"{cand.paper_id}|{quote}".encode("utf-8")
        ).hexdigest()[:10]
        claim = Claim(
            claim_id=claim_id,
            paper_id=cand.paper_id,
            claim_type=cand.claim_type,
            text=_trim_words(normalize_text(cand.text), 500),
            evidence=ClaimEvidence(url=cand.url, page=page, section=section, quote=quote),
            confidence=confidence,
            extracted_by=extracted_by,
        )
        # 6. dedup / merge (exact quote id, then near-duplicate text)
        if claim_id in by_id:
            prev = by_id[claim_id]
            if confidence == "high" and prev.confidence != "high":
                claim.extracted_by_extra = prev.extracted_by
                by_id[claim_id] = claim
            elif prev.extracted_by != claim.extracted_by:
                prev.extracted_by_extra = claim.extracted_by
            continue
        dup = None
        for prev in by_id.values():
            if prev.paper_id == claim.paper_id and prev.claim_type == claim.claim_type:
                if difflib.SequenceMatcher(None, prev.text, claim.text).ratio() >= 0.9:
                    dup = prev
                    break
        if dup is not None:
            if confidence == "high" and dup.confidence != "high":
                claim.extracted_by_extra = dup.extracted_by
                by_id[dup.claim_id] = claim
            elif dup.extracted_by != claim.extracted_by:
                dup.extracted_by_extra = claim.extracted_by
            continue
        by_id[claim_id] = claim

    out.accepted = list(by_id.values())
    return out