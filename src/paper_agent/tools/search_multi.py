"""Multi-source search: arXiv + OpenAlex, cross-source dedup, deterministic ranking.

Dedup key priority: arXiv id > DOI > normalized title + same year (manual §10.5:
different versions/years are different records). Ranking: best source relevance
rank ascending, then cited_by_count descending, then paper_id (deterministic).
Partial source failure keeps the other source's results and records source_errors.
"""

from __future__ import annotations

from ..config import Limits, load_limits
from .openalex import OpenAlexSearcher
from .schemas import Paper, SearchResult
from .search import ArxivSearcher


class MultiSourceSearcher:
    def __init__(self, arxiv=None, openalex=None, limits: Limits | None = None, host_limiter=None):
        self.limits = limits or load_limits()
        self.arxiv = arxiv or ArxivSearcher(limits=self.limits, host_limiter=host_limiter)
        self.openalex = openalex or OpenAlexSearcher(limits=self.limits, host_limiter=host_limiter)

    @staticmethod
    def _same(a: Paper, b: Paper) -> bool:
        if a.paper_id.startswith("arxiv:") and a.paper_id == b.paper_id:
            return True
        if a.doi and b.doi and a.doi.lower() == b.doi.lower():
            return True
        if a.title.strip().lower() == b.title.strip().lower() and a.year == b.year:
            return True
        return False

    @staticmethod
    def _merge(a: Paper, b: Paper) -> Paper:
        sources = list(dict.fromkeys(a.sources + b.sources))
        return a.model_copy(update={
            "pdf_url": a.pdf_url or b.pdf_url,
            "doi": a.doi or b.doi,
            "cited_by_count": max(a.cited_by_count or 0, b.cited_by_count or 0) or None,
            "abstract": a.abstract if len(a.abstract) >= len(b.abstract) else b.abstract,
            "authors": a.authors or b.authors,
            "sources": sources,
            "source": "merged" if len(sources) > 1 else a.source,
        })

    def search(self, query: str, max_results: int | None = None) -> SearchResult:
        top_k = max_results or self.limits.search_top_k
        per_source = min(self.limits.max_candidates, max(top_k * 2, top_k))
        ra = self.arxiv.search(query, max_results=per_source)
        ro = self.openalex.search(query, max_results=per_source)
        source_errors = {}
        if ra.error is not None:
            source_errors["arxiv"] = ra.error
        if ro.error is not None:
            source_errors["openalex"] = ro.error
        if ra.error is not None and ro.error is not None:
            return SearchResult(query=query, error=ra.error, source_errors=source_errors)
        groups: list[dict] = []
        for rank, p in [(i, p) for i, p in enumerate(ra.papers)] + [(i, p) for i, p in enumerate(ro.papers)]:
            match = next((g for g in groups if self._same(g["paper"], p)), None)
            if match is not None:
                match["rank"] = min(match["rank"], rank)
                match["paper"] = self._merge(match["paper"], p)
            else:
                groups.append({"rank": rank, "paper": p.model_copy(deep=True)})
        groups.sort(key=lambda g: (g["rank"], -(g["paper"].cited_by_count or 0), g["paper"].paper_id))
        papers = [g["paper"] for g in groups][:top_k]
        return SearchResult(query=query, papers=papers, source_errors=source_errors)