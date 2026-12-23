"""read_paper pipeline contract: artifacts, trace reconstruction, honest paywall failure."""

import json

import httpx
from pdf_helpers import make_pdf

from helpers import FakeClock, make_client

from paper_agent.agents.single import SingleAgent
from paper_agent.config import load_llm_config
from paper_agent.tools.download import PdfDownloader


def make_agent(tmp_path, handler):
    clock = FakeClock()
    dl = PdfDownloader(
        client=make_client(handler),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        cache_root=tmp_path / "cache",
    )
    return SingleAgent(
        out_root=tmp_path / "out",
        downloader=dl,
        llm_config=load_llm_config(env={}),  # rules-only in tests
        db_path=tmp_path / "e.sqlite",
    )


def test_read_pipeline_rules_only(tmp_path):
    pdf_path = make_pdf(
        tmp_path / "src.pdf",
        [
            ["1 Introduction", "We propose a graph-based retrieval framework."],
            ["4 Experiments", "We evaluate on two benchmark datasets."],
        ],
    )
    pdf_bytes = pdf_path.read_bytes()
    agent = make_agent(tmp_path, lambda r: httpx.Response(200, content=pdf_bytes))
    run = agent.read_paper("https://arxiv.org/pdf/2502.01113v3")
    assert run.error is None
    assert run.evidence_path.exists()
    claims = [json.loads(line) for line in run.evidence_path.read_text(encoding="utf-8").splitlines()]
    assert len(claims) >= 1
    assert all(c["evidence"]["quote"] for c in claims)
    trace = [json.loads(line) for line in run.trace_path.read_text(encoding="utf-8").splitlines()]
    tools = [e["tool"] for e in trace if e["event"] == "tool_call"]
    for name in ("download_pdf", "parse_pdf", "extract_claims", "gate"):
        assert name in tools
    assert run.llm_enabled is False


def test_read_paywall_honest(tmp_path):
    agent = make_agent(tmp_path, lambda r: httpx.Response(403, text="forbidden"))
    run = agent.read_paper("https://arxiv.org/pdf/1234.5678")
    assert run.error is not None
    assert run.error.type == "paywall"
    assert run.claims == []
    trace = [json.loads(line) for line in run.trace_path.read_text(encoding="utf-8").splitlines()]
    assert any(e.get("error_type") == "paywall" for e in trace)
    end = [e for e in trace if e["event"] == "run_end"][0]
    assert end["status"] == "error"


def test_read_accepts_bare_arxiv_id(tmp_path):
    pdf_path = make_pdf(tmp_path / "src.pdf", [["1 Introduction", "We propose a framework for review."]])
    pdf_bytes = pdf_path.read_bytes()
    seen = []

    def handler(r):
        seen.append(str(r.url))
        return httpx.Response(200, content=pdf_bytes)

    agent = make_agent(tmp_path, handler)
    run = agent.read_paper("2502.01113")
    assert run.error is None
    assert "arxiv.org/pdf/2502.01113" in seen[0]
    assert run.paper_id == "arxiv:2502.01113"