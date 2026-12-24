"""FastAPI application exposing async survey jobs, SSE progress and Prometheus metrics.

Security & boundary notes:
- Same-origin only (no wildcard CORS middleware enabled).
- Artifact downloads are restricted to a fixed filename whitelist and resolved
  inside the task's own ``out_dir``.
- API responses omit host filesystem absolute ``out_dir`` paths (returning artifact
  download URLs instead).
- LLM result cache is enabled ONLY for this service by default (and overridable);
  CLI, evaluations and ablations never pass an ``llm_cache`` instance.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from importlib import resources
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, field_validator

from .. import __version__
from ..config import Limits, LLMConfig, ServiceOptions, load_limits, load_service_options
from ..llm_runtime import CircuitBreaker, LLMResultCache
from ..metrics import create_metrics_bundle
from .queue import TERMINAL_STATUSES, TaskQueue
from .runner import ARTIFACT_NAMES, TaskRunner

ALLOWED_ARTIFACTS = frozenset(ARTIFACT_NAMES)


class SurveyCreateRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=500, description="Research topic query (1-500 chars)")
    top_k: int = Field(5, ge=1, le=20, description="Number of candidate papers to retrieve (1-20)")
    no_llm: bool = Field(False, description="True forces zero-token mechanical extraction/review")

    @field_validator("query")
    @classmethod
    def _strip_and_validate_query(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("query must not be empty or whitespace-only")
        if len(s) > 500:
            raise ValueError("query must not exceed 500 characters")
        return s


def _load_index_html() -> str:
    return resources.files("paper_agent").joinpath("static/index.html").read_text(encoding="utf-8")


def _format_sse(ev: dict) -> str:
    payload = {"type": ev["event_type"], "ts": ev["created_at"], **ev["data"]}
    return (
        f"id: {ev['id']}\n"
        f"event: {ev['event_type']}\n"
        f"data: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"
    )


async def stream_survey_events(
    queue: TaskQueue,
    task_id: str,
    last_id: int = 0,
    is_disconnected=None,
    *,
    poll_s: float = 0.2,
    keepalive_s: float = 15.0,
    max_stream_s: float = 3600.0,
):
    """Async generator yielding SSE frames until terminal state is completely drained.

    Ordering invariant (prevents TOCTOU premature EOF): read ``status`` BEFORE
    ``events_since``. Every terminal transition commits ``status`` and the ``task_end``
    event in ONE SQLite transaction (commit time C). If ``status`` is observed terminal
    at time T0, then C <= T0, so ``events_since`` executed later at T1 > T0 has snapshot
    time >= C and must include ``task_end`` (unless already yielded, since ``last_id``
    only advances over yielded events). Querying ``events_since`` first and ``get``
    second is UNSAFE: a commit landing between the two queries makes an old empty event
    list pair with a new terminal status, truncating the last event.
    """
    start = time.monotonic()
    last_send = start
    while True:
        if is_disconnected is not None and await is_disconnected():
            return
        task = queue.get(task_id)
        is_terminal = task is None or task["status"] in TERMINAL_STATUSES
        events = queue.events_since(task_id, after_id=last_id, limit=200)
        if events:
            for ev in events:
                last_id = ev["id"]
                last_send = time.monotonic()
                yield _format_sse(ev)
            continue
        if is_terminal:
            return
        now = time.monotonic()
        if now - start > max_stream_s:
            yield ": max stream duration reached\n\n"
            return
        if now - last_send >= keepalive_s:
            yield ": keepalive\n\n"
            last_send = now
        await asyncio.sleep(poll_s)


def _public_task(t: dict | None) -> dict | None:
    if t is None:
        return None
    keys = (
        "task_id", "query", "top_k", "no_llm", "status", "stage", "attempts",
        "requeue_count", "created_at", "started_at", "heartbeat_at", "updated_at",
        "finished_at", "cancel_requested", "run_id", "result", "error", "error_type",
    )
    out = {k: t.get(k) for k in keys}
    arts = (t.get("result") or {}).get("artifacts") or [] if isinstance(t.get("result"), dict) else []
    tid = t["task_id"]
    out["artifact_urls"] = {
        a: f"/api/v1/surveys/{tid}/artifacts/{a}" for a in arts if a in ALLOWED_ARTIFACTS
    }
    return out


def create_app(
    *,
    queue: TaskQueue | None = None,
    task_db_path: Path | str | None = None,
    out_root: Path | str | None = None,
    evidence_db_path: Path | str | None = None,
    pdf_cache_root: Path | str | None = None,
    llm_cache_db_path: Path | str | None = None,
    limits: Limits | None = None,
    service_options: ServiceOptions | None = None,
    llm_config: LLMConfig | None = None,
    searcher=None,
    downloader=None,
    task_fn=None,
    enable_llm_cache: bool | None = None,
    runner: TaskRunner | None = None,
    sse_max_stream_s: float | None = None,
) -> FastAPI:
    limits = limits or load_limits()
    ropts = service_options or load_service_options()
    out_root = Path(out_root or os.environ.get("PAPER_AGENT_SERVICE_OUT_ROOT", "outputs/paper-agent"))
    evidence_db_path = Path(
        evidence_db_path or os.environ.get("PAPER_AGENT_SERVICE_EVIDENCE_DB", ".cache/evidence.sqlite")
    )
    pdf_cache_root = Path(
        pdf_cache_root or os.environ.get("PAPER_AGENT_PDF_CACHE_ROOT", ".cache/pdfs")
    )
    llm_cache_db_path = Path(
        llm_cache_db_path or os.environ.get("PAPER_AGENT_LLM_CACHE_DB", ".cache/llm_cache.sqlite")
    )
    metrics = create_metrics_bundle()
    if queue is None:
        dbp = task_db_path or os.environ.get("PAPER_AGENT_TASK_DB", ".cache/tasks.sqlite")
        queue = TaskQueue(db_path=dbp, metrics=metrics)

    if runner is None:
        cb = CircuitBreaker(
            failure_threshold=limits.llm_circuit_failure_threshold,
            cooldown_s=limits.llm_circuit_cooldown_s,
        )
        use_cache = ropts.llm_cache_enabled if enable_llm_cache is None else bool(enable_llm_cache)
        llm_cache = (
            LLMResultCache(db_path=llm_cache_db_path, ttl_s=ropts.llm_cache_ttl_s)
            if use_cache else None
        )
        runner = TaskRunner(
            queue,
            limits=limits,
            runtime_options=ropts,
            llm_config=llm_config,
            circuit_breaker=cb,
            llm_cache=llm_cache,
            out_root=out_root,
            db_path=Path(evidence_db_path),
            pdf_cache_root=Path(pdf_cache_root),
            searcher=searcher,
            downloader=downloader,
            task_fn=task_fn,
            metrics=metrics,
        )

    max_stream_s = float(
        sse_max_stream_s if sse_max_stream_s is not None
        else os.environ.get("PAPER_AGENT_SSE_MAX_STREAM_S", "3600")
    )
    index_html = _load_index_html()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        queue.sync_queue_depth()
        metrics.llm_circuit_state.set(runner.circuit_breaker.snapshot()["value"])
        runner.start()
        try:
            yield
        finally:
            runner.stop(timeout_s=10.0)

    app = FastAPI(
        title="Paper Agent API",
        version=__version__,
        description=(
            "Evidence-grounded multi-role literature review service. Async tasks run on a "
            "persistent SQLite queue (Q1) with SSE progress, cooperative cancellation, "
            "LLM circuit breaker and Prometheus metrics."
        ),
        lifespan=lifespan,
    )
    app.state.queue = queue
    app.state.runner = runner
    app.state.metrics = metrics
    app.state.circuit_breaker = runner.circuit_breaker
    app.state.llm_cache = runner.llm_cache

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def index():
        return HTMLResponse(content=index_html)

    @app.get("/healthz", tags=["ops"])
    def healthz():
        return {"status": "ok", "version": __version__, "queue": "sqlite-wal"}

    @app.get("/readyz", tags=["ops"])
    def readyz():
        try:
            queue.count_queued()
        except Exception as exc:
            return JSONResponse(
                status_code=503,
                content={"status": "not_ready", "reason": f"queue storage error: {exc}"},
            )
        return {
            "status": "ready",
            "runner_running": runner.running,
            "llm_cache_enabled": runner.llm_cache is not None,
            "circuit_state": runner.circuit_breaker.snapshot()["state"],
        }

    @app.get("/metrics", tags=["ops"], include_in_schema=False)
    def prometheus_metrics():
        queue.sync_queue_depth()
        metrics.llm_circuit_state.set(runner.circuit_breaker.snapshot()["value"])
        return Response(content=metrics.render(), media_type="text/plain; version=0.0.4; charset=utf-8")

    @app.post("/api/v1/surveys", status_code=202, tags=["surveys"])
    def submit_survey(body: SurveyCreateRequest):
        t = queue.enqueue(query=body.query, top_k=body.top_k, no_llm=body.no_llm)
        return _public_task(t)

    @app.get("/api/v1/surveys", tags=["surveys"])
    def list_surveys(limit: int = Query(default=20, ge=1, le=100)):
        return {"tasks": [_public_task(t) for t in queue.list(limit=limit)]}

    @app.get("/api/v1/surveys/{task_id}", tags=["surveys"])
    def get_survey(task_id: str):
        t = queue.get(task_id)
        if t is None:
            raise HTTPException(status_code=404, detail="task not found")
        return _public_task(t)

    @app.post("/api/v1/surveys/{task_id}/cancel", tags=["surveys"])
    def cancel_survey(task_id: str):
        t = queue.request_cancel(task_id)
        if t is None:
            raise HTTPException(status_code=404, detail="task not found")
        return _public_task(t)

    @app.get("/api/v1/surveys/{task_id}/events", tags=["surveys"])
    async def survey_events(
        request: Request,
        task_id: str,
        since: int | None = Query(default=None, ge=0),
    ):
        if queue.get(task_id) is None:
            raise HTTPException(status_code=404, detail="task not found")
        last_id = 0
        if since is not None:
            last_id = max(0, since)
        else:
            raw_hdr = request.headers.get("last-event-id")
            if raw_hdr:
                try:
                    last_id = max(0, int(raw_hdr.strip()))
                except ValueError:
                    last_id = 0

        keepalive_s = float(ropts.sse_keepalive_s)
        poll_s = float(ropts.sse_poll_interval_s)

        return StreamingResponse(
            stream_survey_events(
                queue, task_id, last_id,
                is_disconnected=request.is_disconnected,
                poll_s=poll_s,
                keepalive_s=keepalive_s,
                max_stream_s=max_stream_s,
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/v1/surveys/{task_id}/artifacts/{filename}", tags=["surveys"])
    def get_artifact(task_id: str, filename: str):
        t = queue.get(task_id)
        if t is None:
            raise HTTPException(status_code=404, detail="task not found")
        if filename not in ALLOWED_ARTIFACTS:
            raise HTTPException(
                status_code=400,
                detail=f"artifact {filename!r} not in allowed whitelist",
            )
        out_dir_str = t.get("out_dir")
        if not out_dir_str:
            raise HTTPException(status_code=404, detail="task has not produced artifacts yet")
        out_dir = Path(out_dir_str).resolve()
        candidate = (out_dir / filename).resolve()
        if candidate.parent != out_dir or candidate.name != filename:
            raise HTTPException(status_code=400, detail="invalid artifact path")
        if not candidate.is_file():
            raise HTTPException(status_code=404, detail="artifact not found on disk")
        return FileResponse(str(candidate), filename=filename)

    return app
