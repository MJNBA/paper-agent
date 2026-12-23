"""expand_citations: OpenAlex reference/citing expansion, depth- and budget-capped.

Manual §3.5: depth <= citation_expand_depth, total <= max_candidates; cycles
terminate via visited set; truncation is flagged honestly, never silent.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from ..config import Limits, load_limits
from .openalex import OpenAlexSearcher, map_work
from .schemas import Paper, ToolError


class ExpandResult(BaseModel):
    papers: list[Paper] = Field(default_factory=list)
    visited: list[str] = Field(default_factory=list)
    truncated: bool = False
    error: ToolError | None = None


class CitationExpander:
    def __init__(self, searcher: OpenAlexSearcher, limits: Limits | None = None):
        self.searcher = searcher
        self.limits = limits or load_limits()

    def expand(self, paper_id: str, depth: int = 1) -> ExpandResult:
        depth = max(1, min(depth, self.limits.citation_expand_depth))
        seed = paper_id.split(":")[-1]
        visited = {seed}
        frontier = [seed]
        collected: list[Paper] = []
        truncated = False
        for _ in range(depth):
            next_frontier: list[str] = []
            for wid in frontier:
                work = self.searcher.get_work(wid)
                if work is None:
                    continue
                refs = [r.rsplit("/", 1)[-1] for r in (work.get("referenced_works") or [])]
                citing = [c.get("id", "").rsplit("/", 1)[-1] for c in self.searcher.get_citing(wid)]
                for cand in refs + citing:
                    if cand and cand not in visited:
                        visited.add(cand)
                        next_frontier.append(cand)
            if not next_frontier:
                break
            for w in self.searcher.get_works(next_frontier):
                if len(collected) >= self.limits.max_candidates:
                    truncated = True
                    break
                p = map_work(w)
                if p is not None:
                    collected.append(p)
            if truncated:
                break
            frontier = next_frontier
        return ExpandResult(papers=collected, visited=sorted(visited), truncated=truncated)