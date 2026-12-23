"""Config tests: manual §3.5 caps must live in config, with safe overrides."""

import pytest

from paper_agent.config import Limits, load_limits


def test_defaults_match_manual():
    lim = load_limits(env={})
    assert lim.max_candidates == 20
    assert lim.max_deep_read == 8
    assert lim.citation_expand_depth == 2
    assert lim.max_reviewer_rewrites == 2
    assert lim.search_top_k == 5


def test_env_override():
    lim = load_limits(
        env={
            "PAPER_AGENT_MAX_DEEP_READ": "3",
            "PAPER_AGENT_REQUEST_INTERVAL_S": "1.5",
        }
    )
    assert lim.max_deep_read == 3
    assert lim.request_interval_s == 1.5


def test_invalid_override_rejected():
    with pytest.raises(ValueError):
        load_limits(env={"PAPER_AGENT_MAX_CANDIDATES": "abc"})
    with pytest.raises(ValueError):
        load_limits(env={"PAPER_AGENT_MAX_CANDIDATES": "0"})


def test_limits_frozen():
    lim = Limits()
    with pytest.raises(AttributeError):
        lim.max_candidates = 99  # type: ignore[misc]