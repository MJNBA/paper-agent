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


# --- M2: read subcommand ---


def test_read_command_ok(monkeypatch, capsys, tmp_path):
    from types import SimpleNamespace

    run = SimpleNamespace(
        run_id="r2",
        out_dir=tmp_path,
        error=None,
        claims=[{"claim_id": "c-1"}],
        rejected=[],
        llm_enabled=False,
        paper_id="arxiv:2502.01113",
        evidence_path=tmp_path / "evidence.jsonl",
        rejected_path=tmp_path / "rejected.jsonl",
        trace_path=tmp_path / "trace.jsonl",
    )

    class StubAgent:
        def __init__(self, *a, **k):
            pass

        def read_paper(self, target, **k):
            return run

    monkeypatch.setattr("paper_agent.cli.SingleAgent", StubAgent)
    assert main(["read", "2502.01113", "--out", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "evidence.jsonl" in out
    assert "claims" in out.lower()


def test_read_command_error_exit(monkeypatch, capsys, tmp_path):
    from types import SimpleNamespace

    from paper_agent.tools.schemas import ToolError

    run = SimpleNamespace(
        run_id="r3",
        out_dir=tmp_path,
        error=ToolError(type="paywall", message="refused"),
        claims=[],
        rejected=[],
        llm_enabled=False,
        paper_id="arxiv:1234.5678",
        evidence_path=tmp_path / "e.jsonl",
        rejected_path=tmp_path / "r.jsonl",
        trace_path=tmp_path / "t.jsonl",
    )

    class StubAgent:
        def __init__(self, *a, **k):
            pass

        def read_paper(self, target, **k):
            return run

    monkeypatch.setattr("paper_agent.cli.SingleAgent", StubAgent)
    assert main(["read", "1234.5678"]) == 2
    assert "paywall" in capsys.readouterr().err


# --- M3: survey subcommand ---


def test_survey_command_ok(monkeypatch, capsys, tmp_path):
    from types import SimpleNamespace

    run = SimpleNamespace(
        run_id="r4",
        out_dir=tmp_path,
        error=None,
        papers=[{"paper_id": "arxiv:2502.01113"}],
        claims=[{"claim_id": "c-1"}],
        verdicts=[],
        demoted=[],
        rewrite_rounds=0,
        steps=8,
        tokens_used=0,
        truncated=False,
        paths={"review": tmp_path / "review.md", "comparison": tmp_path / "comparison.csv"},
    )

    def stub_run_survey(query, **kwargs):
        return run

    monkeypatch.setattr("paper_agent.cli.run_survey", stub_run_survey)
    assert main(["survey", "graph rag", "--out", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "review.md" in out
    assert "comparison.csv" in out


def test_survey_command_error_exit(monkeypatch, capsys, tmp_path):
    from types import SimpleNamespace

    from paper_agent.tools.schemas import ToolError

    run = SimpleNamespace(
        run_id="r5",
        out_dir=tmp_path,
        error=ToolError(type="empty_result", message="nothing found"),
        papers=[],
        claims=[],
        verdicts=[],
        demoted=[],
        rewrite_rounds=0,
        steps=1,
        tokens_used=0,
        truncated=False,
        paths={},
    )
    monkeypatch.setattr("paper_agent.cli.run_survey", lambda q, **k: run)
    assert main(["survey", "nothing"]) == 2
    assert "empty_result" in capsys.readouterr().err