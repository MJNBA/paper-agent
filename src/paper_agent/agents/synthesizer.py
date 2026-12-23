"""Synthesizer role: evidence-only review + comparison (manual §3.2 boundary).

Consumes only papers.jsonl + evidence.jsonl grade data; never PDF full text,
never facts beyond evidence. Rewriting = demotion, handled by the graph.
"""

from __future__ import annotations

from ..tools.compare import ComparisonResult, compare_papers
from ..tools.schemas import Claim, Paper
from ..tools.synthesize import SynthesisResult, synthesize_review


class SynthesizerRole:
    def run(
        self,
        query: str,
        papers: list[Paper],
        claims: list[Claim],
        demoted: list[Claim] | None = None,
    ) -> tuple[SynthesisResult, ComparisonResult]:
        syn = synthesize_review(query, papers, claims, demoted)
        comp = compare_papers(claims + (demoted or []), papers)
        return syn, comp