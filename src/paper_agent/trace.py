"""JSONL tool-call tracing (local primary channel, no external service required).

Every tool call records: args summary, duration_ms, result_count, error_type.
LangGraph can also emit LangSmith traces implicitly if the host environment sets
``LANGSMITH_TRACING=true`` and a valid LangSmith key (the ``langsmith`` package is
a transitive dependency of ``langgraph``). Paper Agent does not wrap or assert
LangSmith delivery; ``trace.jsonl`` is always written locally and is the
authoritative, reproducible audit channel.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


class TraceLogger:
    def __init__(self, path: Path | None, run_id: str, listener=None):
        self.path = Path(path) if path is not None else None
        self.run_id = run_id
        self.listener = listener  # optional callable(record_dict); never breaks tracing
        self.events: list[dict] = []
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, event: str, **fields) -> dict:
        record = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "run_id": self.run_id,
            "event": event,
            **fields,
        }
        self.events.append(record)
        if self.path is not None:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        if self.listener is not None:
            try:
                self.listener(record)
            except Exception:
                # Observers must never break the research pipeline itself.
                pass
        return record

    def log_tool(
        self,
        tool: str,
        args: dict,
        duration_ms: float,
        result_count: int,
        error_type: str | None = None,
        role: str | None = None,
    ) -> dict:
        return self.log(
            "tool_call",
            tool=tool,
            args=args,
            duration_ms=round(duration_ms, 2),
            result_count=result_count,
            error_type=error_type,
            role=role,
        )