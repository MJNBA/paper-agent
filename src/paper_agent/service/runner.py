"""Embedded worker pool executing survey tasks from the Q1 SQLite queue.

Runs inside the FastAPI process (same process, worker threads executing the
synchronous ``run_survey`` pipeline so the asyncio event loop is never blocked).
Cross-task shared resources protect external services and account balance:
- one ``CircuitBreaker`` shared across all workers/roles,
- optional one ``LLMResultCache`` (only when explicitly enabled for the service),
- one ``HostRateLimiter`` per hostname (arXiv 3s / OpenAlex 0.2s polite spacing),
- PDF disk cache shared under ``.cache/pdfs`` with TTL/ETag revalidation.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from ..config import Limits, LLMConfig, load_limits, load_llm_config, load_service_options
from ..llm_runtime import CircuitBreaker, LLMResultCache
from ..ratelimit import HostRateLimiter
from ..tools.download import PdfDownloader
from .queue import TaskQueue

logger = logging.getLogger("paper_agent.service")

STAGE_LABELS = {
    "starting": "任务已领取，准备检索",
    "searcher": "Searcher：多源检索与去重",
    "reader": "Reader：PDF 下载、解析、证据抽取与机械门禁",
    "synthesizer": "Synthesizer：汇总证据并渲染对比与综述",
    "reviewer": "Reviewer：引用机械定位 + 语义核验",
}

ARTIFACT_NAMES = (
    "review.md",
    "comparison.csv",
    "papers.bib",
    "evidence.jsonl",
    "papers.jsonl",
    "review_report.jsonl",
    "rejected.jsonl",
    "trace.jsonl",
)


class TaskRunner:
    def __init__(
        self,
        queue: TaskQueue,
        *,
        limits: Limits | None = None,
        runtime_options=None,
        llm_config: LLMConfig | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        llm_cache: LLMResultCache | None = None,
        host_limiter: HostRateLimiter | None = None,
        out_root: Path | str = Path("outputs/paper-agent"),
        db_path: Path | str = Path(".cache/evidence.sqlite"),
        pdf_cache_root: Path | str = Path(".cache/pdfs"),
        llm_cache_db_path: Path | str = Path(".cache/llm_cache.sqlite"),
        searcher=None,
        downloader=None,
        task_fn: Callable | None = None,
        metrics=None,
    ):
        self.queue = queue
        self.metrics = metrics if metrics is not None else queue.metrics
        self.limits = limits or load_limits()
        self.ropts = runtime_options or load_service_options()
        if self.ropts.task_stale_after_s <= 2.0 * self.ropts.task_heartbeat_interval_s:
            raise ValueError(
                "task_stale_after_s must be > 2 * task_heartbeat_interval_s "
                "so healthy heartbeats are never misclassified as worker loss"
            )
        self.llm_config = llm_config
        self.circuit_breaker = circuit_breaker or CircuitBreaker(
            failure_threshold=self.limits.llm_circuit_failure_threshold,
            cooldown_s=self.limits.llm_circuit_cooldown_s,
            on_transition=self._on_circuit_transition,
        )
        self.host_limiter = host_limiter or HostRateLimiter()
        self.llm_cache = llm_cache
        if self.llm_cache is None and self.ropts.llm_cache_enabled:
            self.llm_cache = LLMResultCache(
                db_path=llm_cache_db_path, ttl_s=self.ropts.llm_cache_ttl_s
            )
        self.out_root = Path(out_root)
        self.db_path = Path(db_path)
        self.pdf_cache_root = Path(pdf_cache_root)
        self.searcher = searcher
        self.downloader = downloader
        self._task_fn = task_fn

        self._stop_event = threading.Event()
        self._threads: list[threading.Thread] = []
        self._reaper_thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._running = False

    # --- lifecycle ---

    @property
    def running(self) -> bool:
        return self._running

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._stop_event.clear()
            # Immediate startup sweep recovers tasks orphaned by a previous process crash.
            self.queue.reap_stale(
                self.ropts.task_stale_after_s, self.ropts.task_max_attempts
            )
            self._threads = []
            for i in range(self.ropts.service_workers):
                wid = f"worker-{uuid.uuid4().hex[:8]}-{i}"
                t = threading.Thread(
                    target=self._worker_loop, args=(wid,), name=f"pa-{wid}", daemon=True
                )
                t.start()
                self._threads.append(t)
            self._reaper_thread = threading.Thread(
                target=self._reaper_loop, name="pa-lease-reaper", daemon=True
            )
            self._reaper_thread.start()
            self._running = True

    def stop(self, timeout_s: float = 10.0) -> None:
        with self._lock:
            self._stop_event.set()
            threads = list(self._threads) + (
                [self._reaper_thread] if self._reaper_thread is not None else []
            )
        # Cooperative cancellation flag also triggers running tasks to stop at next checkpoint.
        deadline = time.monotonic() + max(0.0, timeout_s)
        for t in threads:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            t.join(timeout=remaining)
        with self._lock:
            self._running = False

    # --- internal loops ---

    def _on_circuit_transition(self, from_state: str, to_state: str) -> None:
        if self.metrics is not None:
            try:
                self.metrics.llm_circuit_transitions_total.labels(to_state=to_state).inc()
            except Exception:
                pass

    def _reaper_loop(self) -> None:
        interval = max(0.5, min(self.ropts.task_stale_after_s / 2.0, 10.0))
        while not self._stop_event.wait(interval):
            try:
                self.queue.reap_stale(
                    self.ropts.task_stale_after_s, self.ropts.task_max_attempts
                )
            except Exception as exc:
                logger.warning("lease reaper sweep failed: %s", exc)

    def _worker_loop(self, worker_id: str) -> None:
        while not self._stop_event.is_set():
            try:
                task = self.queue.claim(worker_id)
            except Exception as exc:
                logger.warning("queue claim failed (%s); backing off", exc)
                self._stop_event.wait(max(0.5, self.ropts.task_poll_interval_s * 5))
                continue
            if task is None:
                self._stop_event.wait(self.ropts.task_poll_interval_s)
                continue
            self._execute_task(task, worker_id)

    def _default_task_fn(self, task: dict, cancel_check, trace_listener):
        from ..graph import run_survey

        if task["no_llm"]:
            llm_cfg = LLMConfig(
                provider="none", model="", base_url="", enabled=False,
                disable_reason="task requested no_llm=true (mechanical mode, zero LLM tokens)",
            )
        else:
            llm_cfg = self.llm_config if self.llm_config is not None else load_llm_config()
        downloader = self.downloader or PdfDownloader(
            limits=self.limits, cache_root=self.pdf_cache_root, host_limiter=self.host_limiter
        )
        return run_survey(
            task["query"],
            out_root=self.out_root,
            limits=self.limits,
            searcher=self.searcher,
            downloader=downloader,
            llm_config=llm_cfg,
            db_path=self.db_path,
            top_k=task["top_k"],
            circuit_breaker=self.circuit_breaker,
            llm_cache=self.llm_cache,
            runtime_options=self.ropts,
            host_limiter=self.host_limiter,
            cancel_check=cancel_check,
            trace_listener=trace_listener,
        )

    def _execute_task(self, task: dict[str, Any], worker_id: str) -> None:
        task_id = task["task_id"]
        run_meta: dict[str, Any] = {}

        def cancel_check() -> bool:
            return self._stop_event.is_set() or self.queue.is_cancel_requested(task_id)

        def trace_listener(rec: dict) -> None:
            try:
                ev = rec.get("event")
                if ev == "run_start":
                    run_meta["llm_enabled"] = rec.get("llm_enabled")
                    run_meta["llm_model"] = rec.get("llm_model")
                    self.queue.record_event(
                        task_id, "progress",
                        {"event": "run_start", "llm_enabled": rec.get("llm_enabled"), "llm_model": rec.get("llm_model")},
                    )
                elif ev == "role_start":
                    role = str(rec.get("role") or "unknown")
                    self.queue.set_stage(task_id, role, worker_id=worker_id)
                    self.queue.record_event(
                        task_id, "stage",
                        {"stage": role, "label": STAGE_LABELS.get(role, role)},
                    )
                elif ev == "tool_call":
                    tool = str(rec.get("tool") or "unknown")
                    err_type = rec.get("error_type")
                    args = rec.get("args") if isinstance(rec.get("args"), dict) else {}
                    self.queue.record_event(
                        task_id, "tool",
                        {
                            "tool": tool,
                            "role": rec.get("role"),
                            "result_count": rec.get("result_count"),
                            "duration_ms": rec.get("duration_ms"),
                            "error_type": err_type,
                            "paper_id": args.get("paper_id"),
                            "cached": args.get("cached"),
                        },
                    )
                    if err_type and self.metrics is not None:
                        self.metrics.tool_errors_total.labels(
                            tool=tool, error_type=str(err_type)
                        ).inc()
                    if tool == "download_pdf" and self.metrics is not None and err_type is None:
                        outcome = "hit" if args.get("cached") else "miss"
                        self.metrics.cache_events_total.labels(kind="pdf", outcome=outcome).inc()
                elif ev == "llm_usage":
                    stage_raw = rec.get("stage")
                    stage = "extraction" if stage_raw == "extract" else str(stage_raw or "review")
                    toks = int(rec.get("total_tokens") or 0)
                    ch = int(rec.get("cache_hits") or 0)
                    if self.metrics is not None:
                        if toks > 0:
                            self.metrics.llm_tokens_total.labels(stage=stage).inc(toks)
                        if ch > 0:
                            self.metrics.cache_events_total.labels(kind="llm", outcome="hit").inc(ch)
                    self.queue.record_event(
                        task_id, "usage",
                        {"stage": stage, "total_tokens": toks, "cache_hits": ch},
                    )
                elif ev in ("run_cancelled", "budget_truncated", "source_degraded"):
                    payload = {
                        k: rec.get(k) for k in ("where", "paper_id", "source_errors") if k in rec
                    }
                    payload["event"] = ev
                    self.queue.record_event(task_id, "progress", payload)
                elif ev == "rewrite":
                    self.queue.record_event(
                        task_id, "progress",
                        {"event": "filter_demote", "round": rec.get("round"), "demoted": rec.get("demoted")},
                    )
            except Exception:
                # Progress reporting is best-effort and must never fail research work.
                pass

        hb_stop = threading.Event()

        def _heartbeat_loop() -> None:
            interval = self.ropts.task_heartbeat_interval_s
            while not hb_stop.wait(interval):
                try:
                    self.queue.heartbeat(task_id, worker_id)
                except Exception:
                    pass

        hb_thread = threading.Thread(
            target=_heartbeat_loop, name=f"pa-hb-{task_id[:8]}", daemon=True
        )
        hb_thread.start()

        status = "failed"
        result_summary: dict[str, Any] | None = None
        error_obj: dict[str, Any] | None = None
        run_id = None
        out_dir_str = None
        try:
            if cancel_check():
                status = "cancelled"
                result_summary = {"cancelled": True, "message": "cancelled before execution"}
            else:
                fn = self._task_fn or self._default_task_fn
                res = fn(task, cancel_check=cancel_check, trace_listener=trace_listener)
                run_id = getattr(res, "run_id", None)
                out_dir = getattr(res, "out_dir", None)
                out_dir_str = str(out_dir) if out_dir is not None else None
                verdicts = list(getattr(res, "verdicts", []) or [])
                semantic_checked = sum(
                    1 for v in verdicts if getattr(v, "semantic_checked", False)
                )
                out_p = Path(out_dir_str) if out_dir_str else None
                available_artifacts = []
                if out_p is not None:
                    available_artifacts = [n for n in ARTIFACT_NAMES if (out_p / n).exists()]
                result_summary = {
                    "run_id": run_id,
                    "query": task["query"],
                    "papers": len(getattr(res, "papers", []) or []),
                    "active_claims": len(getattr(res, "claims", []) or []),
                    "demoted": len(getattr(res, "demoted", []) or []),
                    "verdicts": len(verdicts),
                    "semantic_checked_claims": semantic_checked,
                    "filter_rounds": getattr(res, "filter_rounds", getattr(res, "rewrite_rounds", 0)),
                    "steps": getattr(res, "steps", 0),
                    "tokens_used": getattr(res, "tokens_used", 0),
                    "extraction_tokens": getattr(res, "extraction_tokens", 0),
                    "review_tokens": getattr(res, "review_tokens", 0),
                    "latency_s": getattr(res, "latency_s", 0.0),
                    "truncated": bool(getattr(res, "truncated", False)),
                    "cancelled": bool(getattr(res, "cancelled", False)),
                    "llm_enabled": run_meta.get("llm_enabled"),
                    "llm_model": run_meta.get("llm_model"),
                    "paper_errors": len(getattr(res, "paper_errors", {}) or {}),
                    "source_errors": getattr(res, "source_errors", {}) or {},
                    "artifacts": available_artifacts,
                }
                is_cancelled = bool(getattr(res, "cancelled", False))
                survey_err = getattr(res, "error", None)
                if is_cancelled:
                    status = "cancelled"
                elif survey_err is not None:
                    status = "failed"
                    error_obj = {
                        "type": getattr(survey_err, "type", "survey_error"),
                        "message": getattr(survey_err, "message", str(survey_err)),
                        "retryable": bool(getattr(survey_err, "retryable", False)),
                    }
                else:
                    status = "succeeded"
        except Exception as exc:
            logger.exception("task %s raised an unhandled exception", task_id)
            if self.queue.is_cancel_requested(task_id) or self._stop_event.is_set():
                status = "cancelled"
                result_summary = {
                    "cancelled": True,
                    "message": "stopped on shutdown/cancellation with exception",
                    "error_detail": f"{type(exc).__name__}: {str(exc)[:300]}",
                }
            else:
                status = "failed"
                error_obj = {
                    "type": "internal_error",
                    "message": f"{type(exc).__name__}: {str(exc)[:500]}",
                    "retryable": False,
                }
        finally:
            hb_stop.set()
            hb_thread.join(timeout=2.0)

        ok = self.queue.complete(
            task_id, worker_id, status,
            result=result_summary, error=error_obj, run_id=run_id, out_dir=out_dir_str,
        )
        if not ok:
            # Lost lease (another worker claimed after timeout) or already finalized.
            logger.warning("task %s completion not applied (lease lost or already finalized)", task_id)
