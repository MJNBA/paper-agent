"""Single-agent pipelines (M1 review baseline + M2 deep-read).

Manual §3.1: no role split before M3. The M1 `run` (review) path is kept
unchanged as the comparison baseline for M3's four-role graph. M2 adds
`read_paper`: download -> parse -> hybrid extract -> gate -> store, with
full JSONL tracing and honest failure artifacts.
"""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ..config import Limits, LLMConfig, load_limits, load_llm_config
from ..store import EvidenceStore, write_evidence_jsonl
from ..tools.download import DownloadResult, PdfDownloader
from ..tools.extract import extract_claims
from ..tools.gate import apply_gate
from ..tools.parse import ParseResult, parse_pdf
from ..tools.schemas import Claim, RejectedClaim, SearchResult, ToolError
from ..tools.search import ArxivSearcher
from ..tools.write_review import write_review
from ..trace import TraceLogger

_ARXIV_ID = re.compile(r"^(?:arxiv:)?(\d{4}\.\d{4,5}(?:v\d+)?)$", re.I)
_ARXIV_URL = re.compile(r"arxiv\.org/(?:pdf|abs)/(.+?)(?:\.pdf)?$", re.I)


@dataclass
class RunResult:
    run_id: str
    out_dir: Path
    review_path: Path
    papers_path: Path
    trace_path: Path
    search: SearchResult
    review_md: str


@dataclass
class ReadResult:
    run_id: str
    out_dir: Path
    paper_id: str
    evidence_path: Path
    rejected_path: Path
    trace_path: Path
    download: DownloadResult
    claims: list[Claim]
    rejected: list[RejectedClaim]
    llm_enabled: bool
    llm_usage: dict | None
    error: ToolError | None


class SingleAgent:
    def __init__(
        self,
        limits: Limits | None = None,
        searcher: ArxivSearcher | None = None,
        out_root: Path = Path("outputs/paper-agent"),
        downloader: PdfDownloader | None = None,
        llm_config: LLMConfig | None = None,
        db_path: Path | None = None,
        llm_client=None,
    ):
        self.limits = limits or load_limits()
        self.searcher = searcher or ArxivSearcher(limits=self.limits)
        self.out_root = Path(out_root)
        self.downloader = downloader
        self.llm_config = llm_config
        self.db_path = Path(db_path) if db_path else Path(".cache/evidence.sqlite")
        self.llm_client = llm_client

    # ---------- M1 baseline (unchanged) ----------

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

    # ---------- M2 deep-read ----------

    def _get_downloader(self) -> PdfDownloader:
        if self.downloader is None:
            self.downloader = PdfDownloader(limits=self.limits)
        return self.downloader

    @staticmethod
    def _resolve_target(target: str) -> tuple[str, str, str] | None:
        """Return (pdf_url, abs_url, paper_id) or None if unresolvable."""
        t = target.strip()
        m = _ARXIV_ID.match(t)
        if m:
            bare = m.group(1)
            pid = f"arxiv:{re.sub(r'v\d+$', '', bare, flags=re.I)}"
            return f"https://arxiv.org/pdf/{bare}", f"https://arxiv.org/abs/{bare}", pid
        if t.startswith(("http://", "https://")):
            mu = _ARXIV_URL.search(t)
            if mu:
                bare = mu.group(1)
                pid = f"arxiv:{re.sub(r'v\d+$', '', bare, flags=re.I)}"
                return t, f"https://arxiv.org/abs/{bare}", pid
            return t, t, f"url:{t}"
        return None

    def read_paper(self, target: str) -> ReadResult:
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        out_dir = self.out_root / run_id
        out_dir.mkdir(parents=True, exist_ok=True)
        trace_path = out_dir / "trace.jsonl"
        evidence_path = out_dir / "evidence.jsonl"
        rejected_path = out_dir / "rejected.jsonl"
        logger = TraceLogger(trace_path, run_id=run_id)

        cfg = self.llm_config if self.llm_config is not None else load_llm_config()
        resolved = self._resolve_target(target)
        if resolved is None:
            err = ToolError(
                type="invalid_input",
                message=f"cannot resolve target {target!r}: use an arXiv id or a public PDF URL",
            )
            logger.log("run_start", mode="read", target=target, llm_enabled=cfg.enabled)
            logger.log("run_end", status="error", error_type=err.type)
            write_evidence_jsonl(evidence_path, [])
            rejected_path.write_text("", encoding="utf-8")
            return ReadResult(
                run_id, out_dir, "", evidence_path, rejected_path, trace_path,
                DownloadResult(url=target, error=err), [], [], cfg.enabled, None, err,
            )
        pdf_url, abs_url, paper_id = resolved
        logger.log(
            "run_start",
            mode="read",
            target=target,
            paper_id=paper_id,
            llm_enabled=cfg.enabled,
            llm_provider=cfg.provider,
            llm_model=cfg.model,
            agent="single-read@v0.2.0",
        )

        def finish_error(err: ToolError, dl: DownloadResult) -> ReadResult:
            write_evidence_jsonl(evidence_path, [])
            rejected_path.write_text("", encoding="utf-8")
            logger.log("run_end", status="error", error_type=err.type)
            return ReadResult(
                run_id, out_dir, paper_id, evidence_path, rejected_path, trace_path,
                dl, [], [], cfg.enabled, None, err,
            )

        t0 = time.perf_counter()
        dl = self._get_downloader().download(pdf_url)
        logger.log_tool(
            "download_pdf",
            {"url": pdf_url},
            (time.perf_counter() - t0) * 1000,
            1 if dl.path else 0,
            dl.error.type if dl.error else None,
        )
        if dl.error is not None:
            return finish_error(dl.error, dl)

        t0 = time.perf_counter()
        parsed = parse_pdf(dl.path, sha256=dl.sha256)
        logger.log_tool(
            "parse_pdf",
            {"path": dl.path, "sha256": dl.sha256},
            (time.perf_counter() - t0) * 1000,
            parsed.n_pages,
            parsed.error.type if parsed.error else None,
        )
        if parsed.error is not None:
            return finish_error(parsed.error, dl)

        t0 = time.perf_counter()
        ext = extract_claims(
            parsed, paper_id, abs_url, self.limits, cfg, self.llm_client
        )
        logger.log_tool(
            "extract_claims",
            {"paper_id": paper_id, "llm_enabled": ext.llm_enabled, "llm_calls": ext.llm_calls},
            (time.perf_counter() - t0) * 1000,
            len(ext.candidates),
            ext.llm_error.type if ext.llm_error else None,
        )
        if ext.llm_usage:
            logger.log("llm_usage", model=cfg.model, **ext.llm_usage)

        t0 = time.perf_counter()
        gate_out = apply_gate(ext.candidates, parsed, self.limits)
        logger.log_tool(
            "gate",
            {"candidates": len(ext.candidates), "rejected": len(gate_out.rejected),
             "corrections": len(gate_out.corrections)},
            (time.perf_counter() - t0) * 1000,
            len(gate_out.accepted),
        )

        t0 = time.perf_counter()
        store = EvidenceStore(self.db_path)
        store.upsert_paper(paper_id, abs_url=abs_url, pdf_url=pdf_url, sha256=dl.sha256)
        inserted = store.add_claims(gate_out.accepted)
        store.close()
        logger.log_tool(
            "store",
            {"db": str(self.db_path)},
            (time.perf_counter() - t0) * 1000,
            inserted,
        )

        write_evidence_jsonl(evidence_path, gate_out.accepted)
        with rejected_path.open("w", encoding="utf-8") as fh:
            for r in gate_out.rejected:
                fh.write(r.model_dump_json() + "\n")

        logger.log(
            "run_end",
            status="ok",
            claims_accepted=len(gate_out.accepted),
            claims_rejected=len(gate_out.rejected),
            llm_enabled=cfg.enabled,
        )
        return ReadResult(
            run_id, out_dir, paper_id, evidence_path, rejected_path, trace_path,
            dl, gate_out.accepted, gate_out.rejected, cfg.enabled, ext.llm_usage, None,
        )