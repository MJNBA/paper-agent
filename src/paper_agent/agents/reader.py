"""Reader role: single-paper download/parse/extract/gate/store (M2 tools reused).

Boundary (manual §3.2): one paper at a time, no conclusions, no cross-paper
inference. SingleAgent (M1/M2 baseline) is intentionally left untouched.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from ..config import Limits, LLMConfig, load_limits, load_llm_config
from ..store import EvidenceStore
from ..tools.download import PdfDownloader
from ..tools.extract import extract_claims
from ..tools.gate import apply_gate
from ..tools.parse import parse_pdf
from ..tools.schemas import Claim, Paper, ToolError


@dataclass
class ReadOutcome:
    claims: list = field(default_factory=list)
    parsed: object = None
    error: ToolError | None = None
    llm_usage: dict | None = None
    rejected: list = field(default_factory=list)


class ReaderRole:
    def __init__(
        self,
        downloader: PdfDownloader | None = None,
        llm_config: LLMConfig | None = None,
        limits: Limits | None = None,
        llm_client=None,
        db_path: Path | None = None,
        *,
        circuit_breaker=None,
        llm_cache=None,
        runtime_options=None,
        host_limiter=None,
    ):
        self.limits = limits or load_limits()
        self.downloader = downloader or PdfDownloader(
            limits=self.limits, host_limiter=host_limiter
        )
        self.llm_config = llm_config if llm_config is not None else load_llm_config()
        self.llm_client = llm_client
        self.db_path = Path(db_path) if db_path else Path(".cache/evidence.sqlite")
        self.circuit_breaker = circuit_breaker
        self.llm_cache = llm_cache
        self.runtime_options = runtime_options

    def read(self, paper: Paper, trace=None) -> ReadOutcome:
        pdf_url = paper.pdf_url
        if not pdf_url and paper.paper_id.startswith("arxiv:"):
            pdf_url = f"https://arxiv.org/pdf/{paper.paper_id.split(':', 1)[1]}"
        if not pdf_url:
            return ReadOutcome(error=ToolError(type="invalid_input", message=f"no PDF URL for {paper.paper_id}"))

        def tr(tool, args, t0, n, err=None):
            if trace is not None:
                trace(tool, args, t0, n, err, role="reader")

        t0 = time.perf_counter()
        dl = self.downloader.download(pdf_url)
        tr("download_pdf", {"url": pdf_url, "paper_id": paper.paper_id, "cached": dl.cached}, t0, 1 if dl.path else 0,
           dl.error.type if dl.error else None)
        if dl.error is not None:
            return ReadOutcome(error=dl.error)

        t0 = time.perf_counter()
        parsed = parse_pdf(dl.path, sha256=dl.sha256)
        tr("parse_pdf", {"path": dl.path, "sha256": dl.sha256}, t0, parsed.n_pages,
           parsed.error.type if parsed.error else None)
        if parsed.error is not None:
            return ReadOutcome(error=parsed.error)

        t0 = time.perf_counter()
        ext = extract_claims(
            parsed, paper.paper_id, paper.abs_url, self.limits, self.llm_config, self.llm_client,
            circuit_breaker=self.circuit_breaker, llm_cache=self.llm_cache,
            runtime_options=self.runtime_options,
        )
        tr("extract_claims", {"paper_id": paper.paper_id, "llm_enabled": ext.llm_enabled,
                              "llm_calls": ext.llm_calls}, t0,
           len(ext.candidates), ext.llm_error.type if ext.llm_error else None)

        t0 = time.perf_counter()
        gate = apply_gate(ext.candidates, parsed, self.limits)
        tr("gate", {"candidates": len(ext.candidates), "rejected": len(gate.rejected)}, t0, len(gate.accepted))

        t0 = time.perf_counter()
        store = EvidenceStore(self.db_path)
        store.upsert_paper(paper.paper_id, abs_url=paper.abs_url, pdf_url=pdf_url,
                           sha256=dl.sha256, title=paper.title, year=paper.year)
        inserted = store.add_claims(gate.accepted)
        store.close()
        tr("store", {"db": str(self.db_path)}, t0, inserted)

        return ReadOutcome(claims=gate.accepted, parsed=parsed, llm_usage=ext.llm_usage, rejected=gate.rejected)