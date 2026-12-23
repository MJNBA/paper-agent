"""Searcher role: multi-source metadata only (manual §3.2 boundary).

Never reads PDF full text; output is papers.jsonl-grade metadata.
"""

from __future__ import annotations

from ..config import Limits, load_limits
from ..tools.schemas import SearchResult
from ..tools.search_multi import MultiSourceSearcher


class SearcherRole:
    def __init__(self, searcher: MultiSourceSearcher | None = None, limits: Limits | None = None):
        self.limits = limits or load_limits()
        self.searcher = searcher or MultiSourceSearcher(limits=self.limits)

    def run(self, query: str, top_k: int | None = None) -> SearchResult:
        return self.searcher.search(query, max_results=top_k)