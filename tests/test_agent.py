"""Single-agent pipeline contract: artifacts, trace reconstruction, honest failure."""

import json

import httpx

from helpers import FakeClock, make_client

from paper_agent.agents.single import SingleAgent
from paper_agent.tools.search import ArxivSearcher


def make_agent(handler, tmp_path):
    clock = FakeClock()
    searcher = ArxivSearcher(
        client=make_client(handler), sleep=clock.sleep, monotonic=clock.monotonic
    )
    return SingleAgent(searcher=searcher, out_root=tmp_path / "outputs")


def test_run_produces_artifacts(tmp_path, sample_atom):
    agent = make_agent(lambda r: httpx.Response(200, text=sample_atom), tmp_path)
    run = agent.run("graph rag")
    assert run.review_path.exists()
    assert run.papers_path.exists()
    assert run.trace_path.exists()
    papers = [json.loads(line) for line in run.papers_path.read_text(encoding="utf-8").splitlines()]
    assert len(papers) == 2
    trace = [json.loads(line) for line in run.trace_path.read_text(encoding="utf-8").splitlines()]
    tools = [e for e in trace if e["event"] == "tool_call"]
    assert [e["tool"] for e in tools] == ["search_papers", "write_review"]
    assert tools[0]["result_count"] == 2
    assert tools[0]["args"]["query"] == "graph rag"
    assert "](https://arxiv.org/abs/" in run.review_md
    assert run.search.error is None


def test_run_failure_is_honest(tmp_path, empty_atom):
    agent = make_agent(lambda r: httpx.Response(200, text=empty_atom), tmp_path)
    run = agent.run("xyzzy nonexistent")
    assert run.search.error.type == "empty_result"
    assert "empty_result" in run.review_md
    trace = [json.loads(line) for line in run.trace_path.read_text(encoding="utf-8").splitlines()]
    search_event = [e for e in trace if e.get("tool") == "search_papers"][0]
    assert search_event["error_type"] == "empty_result"
    end = [e for e in trace if e["event"] == "run_end"][0]
    assert end["status"] == "error"


def test_run_id_unique(tmp_path, sample_atom):
    agent = make_agent(lambda r: httpx.Response(200, text=sample_atom), tmp_path)
    r1 = agent.run("graph rag")
    r2 = agent.run("graph rag")
    assert r1.run_id != r2.run_id
    assert r1.out_dir != r2.out_dir