"""Trace contract: every tool call is reconstructable from trace.jsonl (manual §4)."""

import json

from paper_agent.trace import TraceLogger


def test_trace_writes_jsonl(tmp_path):
    path = tmp_path / "trace.jsonl"
    logger = TraceLogger(path, run_id="run-test")
    logger.log("run_start", query="graph rag")
    logger.log_tool("search_papers", {"query": "graph rag", "max_results": 5}, 123.4, 5, None)
    logger.log_tool("write_review", {"paper_count": 5}, 1.2, 1, None)
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 3
    tool_events = [line for line in lines if line["event"] == "tool_call"]
    assert tool_events[0]["tool"] == "search_papers"
    assert tool_events[0]["result_count"] == 5
    assert "duration_ms" in tool_events[0]
    assert tool_events[0]["error_type"] is None
    assert all(line["run_id"] == "run-test" for line in lines)
    assert all("ts" in line for line in lines)


def test_trace_error_type_recorded(tmp_path):
    logger = TraceLogger(tmp_path / "t.jsonl", run_id="r2")
    logger.log_tool("search_papers", {"query": "x"}, 10.0, 0, "rate_limited")
    assert logger.events[-1]["error_type"] == "rate_limited"