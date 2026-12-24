"""Q1 pure-SQLite persistent task queue (WAL, BEGIN IMMEDIATE, short connections).

Why Q1 (SQLite) instead of Redis/Celery for this single-node research service:
- Zero extra daemon to install/run/secure; survives process restarts on disk.
- ``BEGIN IMMEDIATE`` serializes claim transactions so N worker threads (or N
  processes sharing the SQLite file on the same host) can never claim the same
  task twice.
- Each claim increments ``attempts`` and sets ``worker_id`` + ``heartbeat_at``.
  A companion heartbeat thread refreshes ``heartbeat_at`` while the task runs.
  Stale ``running`` tasks (lease expired) are requeued if ``attempts < max_attempts``
  or marked ``failed`` (``error_type='worker_lost'``) when attempts are exhausted.
- ``task_end`` events are inserted into ``task_events`` **in the same transaction**
  that sets terminal ``status``. Therefore an SSE reader that observes terminal
  status after seeing zero newer events is guaranteed no further events exist.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled"})
VALID_TERMINAL = TERMINAL_STATUSES

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    query TEXT NOT NULL,
    top_k INTEGER NOT NULL,
    no_llm INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0,
    requeue_count INTEGER NOT NULL DEFAULT 0,
    worker_id TEXT,
    created_at REAL NOT NULL,
    started_at REAL,
    heartbeat_at REAL,
    updated_at REAL NOT NULL,
    finished_at REAL,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    run_id TEXT,
    out_dir TEXT,
    result_json TEXT,
    error_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_status_created ON tasks(status, created_at);
CREATE TABLE IF NOT EXISTS task_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    data_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_events_task ON task_events(task_id, id);
"""

# Track open DB connections per process for PRAGMA initialization safety.
_INIT_LOCK = threading.Lock()
_INITIALIZED_PATHS: set[str] = set()


class TaskQueue:
    def __init__(self, db_path: Path | str = Path(".cache/tasks.sqlite"), metrics=None):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.metrics = metrics
        key = str(self.db_path.resolve())
        with _INIT_LOCK:
            with self._connect() as conn:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA busy_timeout=15000")
                conn.executescript(_SCHEMA)
            _INITIALIZED_PATHS.add(key)

    # --- connection helpers (short-lived per operation, never shared across threads) ---

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        return conn

    @contextlib.contextmanager
    def _tx(self, immediate: bool = True):
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            try:
                yield conn
                conn.execute("COMMIT")
            except Exception:
                with contextlib.suppress(Exception):
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    @staticmethod
    def _insert_event(conn: sqlite3.Connection, task_id: str, event_type: str, data: dict) -> None:
        conn.execute(
            "INSERT INTO task_events(task_id, event_type, data_json, created_at) VALUES(?,?,?,?)",
            (task_id, event_type, json.dumps(data, ensure_ascii=False, default=str), time.time()),
        )

    @staticmethod
    def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        d["no_llm"] = bool(d["no_llm"])
        d["cancel_requested"] = bool(d["cancel_requested"])
        d["result"] = json.loads(d["result_json"]) if d["result_json"] else None
        d["error"] = json.loads(d["error_json"]) if d["error_json"] else None
        d["error_type"] = (d["error"] or {}).get("type") if isinstance(d["error"], dict) else None
        d.pop("result_json", None)
        d.pop("error_json", None)
        return d

    # --- producer ---

    def enqueue(self, query: str, top_k: int, no_llm: bool = False) -> dict[str, Any]:
        task_id = str(uuid.uuid4())
        now = time.time()
        with self._tx(immediate=True) as conn:
            conn.execute(
                "INSERT INTO tasks(task_id, query, top_k, no_llm, status, stage, created_at, updated_at) "
                "VALUES(?,?,?,?, 'queued', 'queued', ?, ?)",
                (task_id, query, int(top_k), 1 if no_llm else 0, now, now),
            )
            self._insert_event(
                conn, task_id, "task_queued",
                {"task_id": task_id, "query": query, "top_k": int(top_k), "no_llm": bool(no_llm)},
            )
        if self.metrics is not None:
            self.metrics.tasks_enqueued_total.inc()
            self.sync_queue_depth()
        return self.get(task_id)

    def sync_queue_depth(self) -> None:
        if self.metrics is not None:
            self.metrics.queue_depth.set(self.count_queued())

    # --- consumer / leasing ---

    def claim(self, worker_id: str) -> dict[str, Any] | None:
        now = time.time()
        with self._tx(immediate=True) as conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE status='queued' AND cancel_requested=0 "
                "ORDER BY created_at ASC, task_id ASC LIMIT 1"
            ).fetchone()
            if row is None:
                # Opportunistically settle any queued tasks cancelled before claim.
                stale_cancelled = conn.execute(
                    "SELECT * FROM tasks WHERE status='queued' AND cancel_requested=1 LIMIT 10"
                ).fetchall()
                for r in stale_cancelled:
                    conn.execute(
                        "UPDATE tasks SET status='cancelled', stage='cancelled', finished_at=?, updated_at=? "
                        "WHERE task_id=? AND status='queued'",
                        (now, now, r["task_id"]),
                    )
                    self._insert_event(
                        conn, r["task_id"], "task_end",
                        {"status": "cancelled", "message": "cancelled while queued"},
                    )
                if stale_cancelled:
                    if self.metrics is not None:
                        for _ in stale_cancelled:
                            self.metrics.tasks_total.labels(status="cancelled").inc()
                return None
            cur = conn.execute(
                "UPDATE tasks SET status='running', stage='starting', attempts=attempts+1, "
                "worker_id=?, started_at=?, heartbeat_at=?, updated_at=? "
                "WHERE task_id=? AND status='queued'",
                (worker_id, now, now, now, row["task_id"]),
            )
            if cur.rowcount != 1:
                return None
            new_row = conn.execute(
                "SELECT * FROM tasks WHERE task_id=?", (row["task_id"],)
            ).fetchone()
            attempt = int(new_row["attempts"])
            self._insert_event(
                conn, row["task_id"], "task_started",
                {"task_id": row["task_id"], "worker_id": worker_id, "attempt": attempt},
            )
        self.sync_queue_depth()
        return self._row_to_dict(new_row)

    def heartbeat(self, task_id: str, worker_id: str) -> bool:
        now = time.time()
        with self._tx(immediate=False) as conn:
            cur = conn.execute(
                "UPDATE tasks SET heartbeat_at=?, updated_at=? "
                "WHERE task_id=? AND status='running' AND worker_id=?",
                (now, now, task_id, worker_id),
            )
            return cur.rowcount == 1

    def set_stage(self, task_id: str, stage: str, worker_id: str | None = None) -> None:
        now = time.time()
        with self._tx(immediate=True) as conn:
            if worker_id is not None:
                conn.execute(
                    "UPDATE tasks SET stage=?, updated_at=? WHERE task_id=? AND status='running' AND worker_id=?",
                    (stage, now, task_id, worker_id),
                )
            else:
                conn.execute(
                    "UPDATE tasks SET stage=?, updated_at=? WHERE task_id=? AND status='running'",
                    (stage, now, task_id),
                )

    def record_event(
        self, task_id: str, event_type: str, data: dict, update_stage: str | None = None
    ) -> None:
        with self._tx(immediate=True) as conn:
            self._insert_event(conn, task_id, event_type, data)
            if update_stage is not None:
                conn.execute(
                    "UPDATE tasks SET stage=?, updated_at=? WHERE task_id=? AND status='running'",
                    (update_stage, time.time(), task_id),
                )

    def complete(
        self,
        task_id: str,
        worker_id: str,
        status: str,
        *,
        result: dict | None = None,
        error: dict | None = None,
        run_id: str | None = None,
        out_dir: str | None = None,
    ) -> bool:
        if status not in VALID_TERMINAL:
            raise ValueError(f"invalid terminal status {status!r}")
        now = time.time()
        transitioned = False
        duration_s: float | None = None
        with self._tx(immediate=True) as conn:
            row = conn.execute(
                "SELECT started_at, status FROM tasks WHERE task_id=?", (task_id,)
            ).fetchone()
            if row is None or row["status"] != "running":
                return False
            cur = conn.execute(
                "UPDATE tasks SET status=?, stage=?, finished_at=?, updated_at=?, "
                "result_json=?, error_json=?, run_id=COALESCE(?, run_id), out_dir=COALESCE(?, out_dir) "
                "WHERE task_id=? AND status='running' AND worker_id=?",
                (
                    status, status, now, now,
                    json.dumps(result, ensure_ascii=False, default=str) if result is not None else None,
                    json.dumps(error, ensure_ascii=False, default=str) if error is not None else None,
                    run_id, out_dir, task_id, worker_id,
                ),
            )
            if cur.rowcount == 1:
                transitioned = True
                started = float(row["started_at"] or now)
                duration_s = max(0.0, now - started)
                self._insert_event(
                    conn, task_id, "task_end",
                    {
                        "status": status,
                        "result": result if result is not None else None,
                        "error": error if error is not None else None,
                    },
                )
        if transitioned and self.metrics is not None:
            self.metrics.tasks_total.labels(status=status).inc()
            if duration_s is not None:
                self.metrics.task_duration_seconds.labels(status=status).observe(duration_s)
        self.sync_queue_depth()
        return transitioned

    # --- cancellation & liveness ---

    def is_cancel_requested(self, task_id: str) -> bool:
        with self._tx(immediate=False) as conn:
            row = conn.execute(
                "SELECT cancel_requested FROM tasks WHERE task_id=?", (task_id,)
            ).fetchone()
        return bool(row and row["cancel_requested"])

    def request_cancel(self, task_id: str) -> dict[str, Any] | None:
        now = time.time()
        cancelled_from_queue = False
        with self._tx(immediate=True) as conn:
            row = conn.execute("SELECT status FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                return None
            if row["status"] == "queued":
                cur = conn.execute(
                    "UPDATE tasks SET cancel_requested=1, status='cancelled', stage='cancelled', "
                    "finished_at=?, updated_at=? WHERE task_id=? AND status='queued'",
                    (now, now, task_id),
                )
                if cur.rowcount == 1:
                    cancelled_from_queue = True
                    self._insert_event(
                        conn, task_id, "task_end",
                        {"status": "cancelled", "message": "cancelled while queued"},
                    )
            elif row["status"] == "running":
                conn.execute(
                    "UPDATE tasks SET cancel_requested=1, updated_at=? WHERE task_id=? AND status='running'",
                    (now, task_id),
                )
                self._insert_event(
                    conn, task_id, "cancel_requested",
                    {"message": "cancellation requested; takes effect at next paper/review checkpoint"},
                )
            # Terminal tasks: idempotent no-op (no duplicate task_end event).
        if cancelled_from_queue and self.metrics is not None:
            self.metrics.tasks_total.labels(status="cancelled").inc()
        self.sync_queue_depth()
        return self.get(task_id)

    def reap_stale(self, stale_after_s: float, max_attempts: int) -> list[dict[str, Any]]:
        now = time.time()
        cutoff = now - float(stale_after_s)
        actions: list[dict[str, Any]] = []
        with self._tx(immediate=True) as conn:
            rows = conn.execute(
                "SELECT * FROM tasks WHERE status='running' AND "
                "COALESCE(heartbeat_at, started_at, created_at) < ?",
                (cutoff,),
            ).fetchall()
            for r in rows:
                tid = r["task_id"]
                attempts = int(r["attempts"])
                if attempts < int(max_attempts):
                    new_rq = int(r["requeue_count"]) + 1
                    cur = conn.execute(
                        "UPDATE tasks SET status='queued', stage='queued', worker_id=NULL, "
                        "heartbeat_at=NULL, started_at=NULL, requeue_count=?, updated_at=? "
                        "WHERE task_id=? AND status='running'",
                        (new_rq, now, tid),
                    )
                    if cur.rowcount == 1:
                        self._insert_event(
                            conn, tid, "task_requeued",
                            {
                                "reason": "heartbeat lease expired (worker presumed lost)",
                                "attempts_so_far": attempts,
                                "requeue_count": new_rq,
                            },
                        )
                        actions.append({"task_id": tid, "action": "requeued", "attempts": attempts})
                else:
                    err = {
                        "type": "worker_lost",
                        "message": (
                            f"task heartbeat lease expired ({stale_after_s}s) after "
                            f"{attempts} attempts (max {max_attempts})"
                        ),
                        "retryable": False,
                        "attempts": attempts,
                    }
                    cur = conn.execute(
                        "UPDATE tasks SET status='failed', stage='failed', error_json=?, "
                        "finished_at=?, updated_at=? WHERE task_id=? AND status='running'",
                        (json.dumps(err, ensure_ascii=False), now, now, tid),
                    )
                    if cur.rowcount == 1:
                        self._insert_event(
                            conn, tid, "task_end", {"status": "failed", "error": err, "result": None}
                        )
                        actions.append({"task_id": tid, "action": "failed", "attempts": attempts})
        for a in actions:
            if a["action"] == "failed" and self.metrics is not None:
                self.metrics.tasks_total.labels(status="failed").inc()
        self.sync_queue_depth()
        return actions

    # --- queries ---

    def get(self, task_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            return self._row_to_dict(row)
        finally:
            conn.close()

    def list(self, limit: int = 20) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM tasks ORDER BY created_at DESC, task_id DESC LIMIT ?",
                (max(1, min(int(limit), 200)),),
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]
        finally:
            conn.close()

    def count_queued(self) -> int:
        conn = self._connect()
        try:
            row = conn.execute("SELECT COUNT(*) AS n FROM tasks WHERE status='queued'").fetchone()
            return int(row["n"])
        finally:
            conn.close()

    def events_since(self, task_id: str, after_id: int = 0, limit: int = 200) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT id, event_type, data_json, created_at FROM task_events "
                "WHERE task_id=? AND id > ? ORDER BY id ASC LIMIT ?",
                (task_id, max(0, int(after_id)), max(1, min(int(limit), 1000))),
            ).fetchall()
            out = []
            for r in rows:
                try:
                    data = json.loads(r["data_json"] or "{}")
                except Exception:
                    data = {"raw": r["data_json"]}
                out.append({
                    "id": int(r["id"]),
                    "event_type": r["event_type"],
                    "data": data,
                    "created_at": float(r["created_at"]),
                })
            return out
        finally:
            conn.close()
