"""Single-agent pipeline (M1): query -> search_papers -> write_review.

Manual §3.1: no role split before M3. This deterministic orchestration is the
baseline that M3's four-role graph must match or beat on citation precision.
Artifacts per run: review.md, papers.jsonl, trace.jsonl (manual §6.2 subset).
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ..config import Limits, load_limits
from ..tools.schemas import SearchResult
from ..tools.search import ArxivSearcher
from ..tools.write_review import write_review
from ..trace import TraceLogger


@dataclass
class RunResult:
    run_id: str
    out_dir: Path
    review_path: Path
    papers_path: Path
    trace_path: Path
    search: SearchResult
    review_md: str


class SingleAgent:
    def __init__(
        self,
        limits: Limits | None = None,
        searcher: ArxivSearcher | None = None,
        out_root: Path = Path("outputs/paper-agent"),
    ):
        self.limits = limits or load_limits()
        self.searcher = searcher or ArxivSearcher(limits=self.limits)
        self.out_root = Path(out_root)

    def run(self, query: str, top_k: int | None = None) -> RunResult:
        top_k = top_k if top_k is not None else self.limits.search_top_k
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        out_dir = self.out_root / run_id
        out_dir.mkdir(parents=True, exist_ok=True)
        trace_path = out_dir / "trace.jsonl"
        logger = TraceLogger(trace_path, run_id=run_id)
        logger.log("run_start", query=query, top_k=top_k, agent="single@v0.1.0")

        t0 = time.perf_counter()
        search = self.searcher.search(query, max_results=top_k)
        logger.log_tool(
            "search_papers",
            {"query": query, "max_results": top_k},
            (time.perf_counter() - t0) * 1000,
            len(search.papers),
            search.error.type if search.error else None,
        )

        papers_path = out_dir / "papers.jsonl"
        with papers_path.open("w", encoding="utf-8") as fh:
            for paper in search.papers:
                fh.write(paper.model_dump_json() + "\n")

        t0 = time.perf_counter()
        review_md = write_review(query, search.papers, search.error)
        logger.log_tool(
            "write_review",
            {"query": query, "paper_count": len(search.papers)},
            (time.perf_counter() - t0) * 1000,
            1,
        )
        review_path = out_dir / "review.md"
        review_path.write_text(review_md, encoding="utf-8")

        logger.log(
            "run_end",
            status="error" if search.error else "ok",
            error_type=search.error.type if search.error else None,
        )
        return RunResult(run_id, out_dir, review_path, papers_path, trace_path, search, review_md)