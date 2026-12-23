"""Smoke tests for the minimal CLI (M0 acceptance: prints version)."""

import subprocess
import sys

import pytest

import paper_agent
from paper_agent.cli import main


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])
    assert excinfo.value.code == 0
    assert capsys.readouterr().out.strip() == f"paper-agent {paper_agent.__version__}"


def test_module_entrypoint_version():
    result = subprocess.run(
        [sys.executable, "-m", "paper_agent", "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == f"paper-agent {paper_agent.__version__}"


def test_info_lists_limits(capsys):
    assert main(["info"]) == 0
    out = capsys.readouterr().out
    assert f"paper-agent {paper_agent.__version__}" in out
    assert "max_candidates = 20" in out
    assert "max_reviewer_rewrites = 2" in out


def test_no_args_prints_help(capsys):
    assert main([]) == 0
    assert "usage" in capsys.readouterr().out.lower()


# --- M1: search / review subcommands ---


def _stub_agent_cls(search_result=None, run_result=None):
    class StubSearcher:
        def search(self, query, max_results=None):
            return search_result

    class StubAgent:
        def __init__(self, *args, **kwargs):
            self.searcher = StubSearcher()

        def run(self, query, top_k=None):
            return run_result

    return StubAgent


def test_search_command_ok(monkeypatch, capsys):
    from paper_agent.tools.schemas import Paper, SearchResult

    paper = Paper(
        paper_id="arxiv:2501.14050",
        title="Graph RAG",
        authors=["Alice Zhang"],
        year=2025,
        abstract="x",
        abs_url="https://arxiv.org/abs/2501.14050",
    )
    res = SearchResult(query="graph rag", papers=[paper], total_found=1)
    monkeypatch.setattr("paper_agent.cli.SingleAgent", _stub_agent_cls(search_result=res))
    assert main(["search", "graph rag"]) == 0
    out = capsys.readouterr().out
    assert "Graph RAG" in out
    assert "https://arxiv.org/abs/2501.14050" in out


def test_search_command_error_exit(monkeypatch, capsys):
    from paper_agent.tools.schemas import SearchResult, ToolError

    res = SearchResult(
        query="x",
        papers=[],
        error=ToolError(type="rate_limited", message="busy", retryable=True),
    )
    monkeypatch.setattr("paper_agent.cli.SingleAgent", _stub_agent_cls(search_result=res))
    assert main(["search", "x"]) == 2
    assert "rate_limited" in capsys.readouterr().err


def test_review_command(monkeypatch, capsys, tmp_path):
    from types import SimpleNamespace

    from paper_agent.tools.schemas import SearchResult

    run = SimpleNamespace(
        run_id="r1",
        out_dir=tmp_path,
        review_path=tmp_path / "review.md",
        papers_path=tmp_path / "papers.jsonl",
        trace_path=tmp_path / "trace.jsonl",
        search=SearchResult(query="q", papers=[]),
        review_md="# q",
    )
    monkeypatch.setattr("paper_agent.cli.SingleAgent", _stub_agent_cls(run_result=run))
    assert main(["review", "graph rag", "--out", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "review.md" in out