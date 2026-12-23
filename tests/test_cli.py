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