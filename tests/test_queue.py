"""Unit tests for Q1 pure-SQLite persistent task queue (atomic claim, lease, cancel)."""

import sqlite3
import threading
import time

import pytest

from paper_agent.config import load_service_options
from paper_agent.service.queue import TaskQueue
from paper_agent.service.runner import TaskRunner


def _age_heartbeat(db_path, task_id, age_s=1000.0):
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "UPDATE tasks SET heartbeat_at=? WHERE task_id=?",
            (time.time() - age_s, task_id),
        )
        conn.commit()
    finally:
        conn.close()


def test_atomic_claim_8_threads_40_tasks_exactly_once(tmp_path):
    q = TaskQueue(db_path=tmp_path / "q.sqlite")
    for i in range(40):
        q.enqueue(f"query {i}", top_k=3, no_llm=True)

    executed = []
    exec_lock = threading.Lock()
    stop_after_empty = False

    def worker(idx):
        wid = f"thr-{idx}"
        empty_streak = 0
        while True:
            t = q.claim(wid)
            if t is None:
                empty_streak += 1
                with exec_lock:
                    done = len(executed)
                if done >= 40 or empty_streak > 300:
                    return
                time.sleep(0.005)
                continue
            empty_streak = 0
            with exec_lock:
                executed.append(t["task_id"])
            time.sleep(0.001)
            ok = q.complete(t["task_id"], wid, "succeeded", result={"echo": t["query"]})
            assert ok is True

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not any(t.is_alive() for t in threads)
    assert len(executed) == 40
    assert len(set(executed)) == 40  # every task claimed and executed exactly once
    assert q.count_queued() == 0
    for tid in set(executed):
        row = q.get(tid)
        assert row["status"] == "succeeded" and row["attempts"] == 1
        end_events = [e for e in q.events_since(tid, 0) if e["event_type"] == "task_end"]
        assert len(end_events) == 1  # exactly one task_end per completed task


def test_stale_lease_requeue_then_worker_lost_and_zombie_fencing(tmp_path):
    q = TaskQueue(db_path=tmp_path / "q.sqlite")
    t = q.enqueue("graph rag", top_k=2, no_llm=True)
    tid = t["task_id"]

    c1 = q.claim("w1")
    assert c1 is not None and c1["attempts"] == 1

    # Fresh heartbeat must never be reaped.
    q.heartbeat(tid, "w1")
    assert q.reap_stale(stale_after_s=60.0, max_attempts=2) == []

    # Expire lease -> requeued with requeue_count=1 and attempts preserved.
    _age_heartbeat(q.db_path, tid, age_s=600.0)
    actions = q.reap_stale(stale_after_s=60.0, max_attempts=2)
    assert actions == [{"task_id": tid, "action": "requeued", "attempts": 1}]
    row = q.get(tid)
    assert row["status"] == "queued" and row["requeue_count"] == 1 and row["attempts"] == 1
    assert q.is_cancel_requested(tid) is False

    # Claimed by w2 -> attempts becomes 2.
    c2 = q.claim("w2")
    assert c2 is not None and c2["attempts"] == 2 and c2["worker_id"] == "w2"

    # Zombie worker w1 can neither heartbeat nor complete the task anymore.
    assert q.heartbeat(tid, "w1") is False
    assert q.complete(tid, "w1", "succeeded", result={"fake": True}) is False
    assert q.get(tid)["status"] == "running"

    # Expire w2's lease -> attempts(2) >= max_attempts(2) -> failed with worker_lost.
    _age_heartbeat(q.db_path, tid, age_s=600.0)
    actions2 = q.reap_stale(stale_after_s=60.0, max_attempts=2)
    assert actions2 == [{"task_id": tid, "action": "failed", "attempts": 2}]
    final = q.get(tid)
    assert final["status"] == "failed" and final["error_type"] == "worker_lost"
    ends = [e for e in q.events_since(tid, 0) if e["event_type"] == "task_end"]
    assert len(ends) == 1 and ends[0]["data"]["status"] == "failed"


def test_queued_cancel_never_executed_and_idempotent(tmp_path):
    q = TaskQueue(db_path=tmp_path / "q.sqlite")
    t = q.enqueue("cancel me", top_k=2, no_llm=True)
    tid = t["task_id"]

    c1 = q.request_cancel(tid)
    assert c1["status"] == "cancelled" and c1["cancel_requested"] is True
    assert q.claim("w1") is None  # never handed to a worker

    c2 = q.request_cancel(tid)  # idempotent second cancel
    assert c2["status"] == "cancelled"
    ends = [e for e in q.events_since(tid, 0) if e["event_type"] == "task_end"]
    assert len(ends) == 1
    assert q.request_cancel("nonexistent-id") is None


def test_service_options_bool_zero_and_validation(tmp_path):
    ropts = load_service_options(
        {"PAPER_AGENT_LLM_CACHE_ENABLED": "true", "PAPER_AGENT_LLM_MAX_RETRIES": "0"}
    )
    assert ropts.llm_cache_enabled is True and ropts.llm_max_retries == 0

    for bad in (
        {"PAPER_AGENT_LLM_MAX_RETRIES": "-1"},
        {"PAPER_AGENT_LLM_CACHE_ENABLED": "maybe"},
        {"PAPER_AGENT_SERVICE_WORKERS": "0"},
    ):
        with pytest.raises(ValueError):
            load_service_options(bad)

    # Misconfigured lease shorter than heartbeat interval fails fast.
    with pytest.raises(ValueError):
        TaskRunner(
            TaskQueue(db_path=tmp_path / "invalid.sqlite"),
            runtime_options=load_service_options({
                "PAPER_AGENT_TASK_STALE_AFTER_S": "5",
                "PAPER_AGENT_TASK_HEARTBEAT_INTERVAL_S": "3",
            }),
        )
