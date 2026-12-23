"""compare_papers: long-form comparison CSV with cross-task metric guard.

Manual §10.5: metrics from different tasks must never be hard-compared.
A metric row is 'comparable' only when its dataset context is known AND at
least one other metric row shares the same context; otherwise 'not_comparable'.
Non-metric rows are 'n/a'. Dataset context is extracted deterministically
(first token after 'on'); unknown context stays empty (honest, M4 may refine).
"""

from __future__ import annotations

import csv
import io
import re

from pydantic import BaseModel, Field

from .schemas import Claim, Paper

HEADER = [
    "paper_id", "title", "year", "claim_type", "text",
    "dataset_context", "comparability", "page", "section", "quote", "url",
]
_DATASET = re.compile(r"\bon\s+([A-Za-z0-9][A-Za-z0-9\-]*)", re.I)


class ComparisonResult(BaseModel):
    csv_text: str
    rows: list[dict] = Field(default_factory=list)
    not_comparable_count: int = 0


def _dataset_context(text: str) -> str:
    m = _DATASET.search(text)
    return m.group(1) if m else ""


def compare_papers(claims: list[Claim], papers: list[Paper]) -> ComparisonResult:
    pmap = {p.paper_id: p for p in papers}
    contexts = [_dataset_context(c.text) if c.claim_type == "metric" else "" for c in claims]
    metric_context_counts: dict[str, int] = {}
    for c, ctx in zip(claims, contexts):
        if c.claim_type == "metric" and ctx:
            metric_context_counts[ctx] = metric_context_counts.get(ctx, 0) + 1
    rows = []
    for c, ctx in zip(claims, contexts):
        p = pmap.get(c.paper_id)
        if c.claim_type != "metric":
            comparability = "n/a"
        elif ctx and metric_context_counts.get(ctx, 0) >= 2:
            comparability = "comparable"
        else:
            comparability = "not_comparable"
        rows.append({
            "paper_id": c.paper_id,
            "title": p.title if p else "",
            "year": p.year if p else "",
            "claim_type": c.claim_type,
            "text": c.text,
            "dataset_context": ctx,
            "comparability": comparability,
            "page": c.evidence.page,
            "section": c.evidence.section or "",
            "quote": c.evidence.quote,
            "url": c.evidence.url,
        })
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=HEADER, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return ComparisonResult(
        csv_text=buf.getvalue(),
        rows=rows,
        not_comparable_count=sum(1 for r in rows if r["comparability"] == "not_comparable"),
    )