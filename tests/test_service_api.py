"""API tests for FastAPI service: validation, SSE, cancellation, security, metrics, real pipeline."""

import asyncio
import json
import time
import uuid
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pdf_helpers import make_pdf

from paper_agent.config import load_limits, load_service_options
from paper_agent.graph import SurveyResult
import paper_agent.service.api as api_module
from paper_agent.service.api import create_app, stream_survey_events
from paper_agent.tools.download import PdfDownloader
from paper_agent.tools.schemas import Paper, SearchResult


def fast_service_options(**overrides):
    base = load_service_options(env={})
    vals = dict(
        task_poll_interval_s=0.02,
        task_heartbeat_interval_s=0.1,
        task_stale_after_s=3.0,
        sse_poll_interval_s=0.02,
        sse_keepalive_s=0.15,
    )
    vals.update(overrides)
    return replace(base, **vals)


def make_fake_task_fn(out_root: Path, n_papers=3, delay_per_paper=0.0, initial_idle_s=0.0):
    """Deterministic SurveyResult producer exercising trace_listener -> events/metrics.

    ``initial_idle_s`` guarantees a quiet window with zero trace events emitted from
    this task before ``run_start``, independent of machine speed, for SSE keepalive tests.
    """

    def fn(task, cancel_check=None, trace_listener=None):
        run_id = "run-" + uuid.uuid4().hex[:8]
        remaining_idle = float(initial_idle_s)
        while remaining_idle > 0:
            if cancel_check is not None and cancel_check():
                break
            step = min(0.01, remaining_idle)
            time.sleep(step)
            remaining_idle -= step
        out_dir = out_root / run_id
        out_dir.mkdir(parents=True, exist_ok=True)
        log = trace_listener or (lambda r: None)
        log({"event": "run_start", "run_id": run_id, "llm_enabled": False, "llm_model": ""})
        log({"event": "role_start", "run_id": run_id, "role": "searcher"})
        log({"event": "tool_call", "run_id": run_id, "tool": "search_papers", "role": "searcher",
             "args": {"query": task["query"]}, "result_count": n_papers, "duration_ms": 1.0, "error_type": None})

        log({"event": "role_start", "run_id": run_id, "role": "reader"})
        cancelled = False
        processed = 0
        for i in range(n_papers):
            if cancel_check is not None and cancel_check():
                cancelled = True
                log({"event": "run_cancelled", "run_id": run_id, "where": "reader", "paper_id": f"p{i}"})
                break
            # Sleep in short slices so cooperative cancel takes effect promptly.
            remaining = delay_per_paper
            while remaining > 0:
                if cancel_check is not None and cancel_check():
                    break
                step = min(0.01, remaining)
                time.sleep(step)
                remaining -= step
            if cancel_check is not None and cancel_check():
                cancelled = True
                log({"event": "run_cancelled", "run_id": run_id, "where": "reader", "paper_id": f"p{i}"})
                break
            processed += 1
            log({"event": "tool_call", "run_id": run_id, "tool": "download_pdf", "role": "reader",
                 "args": {"paper_id": f"p{i}", "cached": True}, "result_count": 1, "duration_ms": 0.5, "error_type": None})

        review_text = f"# Review for {task['query']}\n\nProcessed {processed} papers (run {run_id}).\n"
        (out_dir / "review.md").write_text(review_text, encoding="utf-8")
        with (out_dir / "evidence.jsonl").open("w", encoding="utf-8") as fh:
            for i in range(processed):
                rec = {
                    "paper_id": f"arxiv:000{i}", "claim_type": "contribution",
                    "text": f"Claim {i} about {task['query']}",
                    "evidence": {"page": i + 1, "section": "1 Introduction", "quote": f"Exact quote {i}"},
                }
                fh.write(json.dumps(rec) + "\n")
        (out_dir / "comparison.csv").write_text("paper,metric\na,b\n", encoding="utf-8")
        (out_dir / "papers.bib").write_text("@misc{x}\n", encoding="utf-8")
        (out_dir / "papers.jsonl").write_text("", encoding="utf-8")
        (out_dir / "review_report.jsonl").write_text("", encoding="utf-8")
        (out_dir / "rejected.jsonl").write_text("", encoding="utf-8")
        # Non-whitelisted file in same out_dir must never be downloadable.
        (out_dir / "secret.txt").write_text("TOP_SECRET_MARKER", encoding="utf-8")

        log({"event": "role_end", "run_id": run_id, "role": "reader"})
        log({"event": "run_end", "run_id": run_id, "status": "cancelled" if cancelled else "ok"})
        return SurveyResult(
            run_id=run_id, out_dir=out_dir,
            papers=[{"paper_id": f"p{i}"} for i in range(n_papers)],
            claims=[{"claim_id": f"c{i}"} for i in range(processed)],
            tokens_used=0, steps=1, latency_s=0.01, cancelled=cancelled,
        )

    return fn


def build_app(tmp_path, task_fn=None, **kw):
    out_root = tmp_path / "outputs"
    kw.setdefault("task_db_path", tmp_path / "tasks.sqlite")
    kw.setdefault("out_root", out_root)
    kw.setdefault("evidence_db_path", tmp_path / "evidence.sqlite")
    kw.setdefault("pdf_cache_root", tmp_path / "pdfs")
    kw.setdefault("llm_cache_db_path", tmp_path / "llm_cache.sqlite")
    kw.setdefault("service_options", fast_service_options())
    # Always forward an explicit task_fn (or default fake) so tests NEVER hit real network.
    kw["task_fn"] = task_fn if task_fn is not None else make_fake_task_fn(out_root)
    return create_app(**kw)


def wait_for_terminal(client: TestClient, task_id: str, timeout_s: float = 8.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        r = client.get(f"/api/v1/surveys/{task_id}")
        assert r.status_code == 200
        data = r.json()
        if data["status"] in ("succeeded", "failed", "cancelled"):
            return data
        time.sleep(0.03)
    raise AssertionError(f"task {task_id} did not reach terminal state within {timeout_s}s: {data}")


def test_html_health_metrics_and_independent_registries(tmp_path):
    app1 = build_app(tmp_path / "a1")
    app2 = build_app(tmp_path / "a2")  # second create_app must not raise duplicate timeseries
    for app in (app1, app2):
        with TestClient(app) as c:
            r = c.get("/")
            assert r.status_code == 200 and "text/html" in r.headers["content-type"]
            assert "Paper Agent" in r.text and "EventSource" in r.text
            assert "streamlit" not in r.text.lower()
            assert c.get("/healthz").status_code == 200
            rd = c.get("/readyz")
            assert rd.status_code == 200 and rd.json()["status"] == "ready"
            m = c.get("/metrics")
            assert m.status_code == 200
            for metric in (
                "paper_agent_tasks_enqueued_total", "paper_agent_tasks_total",
                "paper_agent_queue_depth", "paper_agent_task_duration_seconds",
                "paper_agent_llm_tokens_total", "paper_agent_llm_circuit_state",
                "paper_agent_llm_circuit_transitions_total", "paper_agent_cache_events_total",
            ):
                assert metric in m.text, metric
            # No wildcard CORS middleware configured.
            assert "access-control-allow-origin" not in c.options("/api/v1/surveys").headers


def test_validation_422_creates_zero_tasks(tmp_path):
    app = build_app(tmp_path)
    with TestClient(app) as c:
        for body in (
            {"query": "", "top_k": 3},
            {"query": "   ", "top_k": 3},
            {"query": "x" * 501, "top_k": 3},
            {"query": "valid query", "top_k": 0},
            {"query": "valid query", "top_k": 21},
        ):
            r = c.post("/api/v1/surveys", json=body)
            assert r.status_code == 422, body
        assert c.get("/api/v1/surveys").json()["tasks"] == []


def test_unknown_task_404_on_all_routes(tmp_path):
    app = build_app(tmp_path)
    with TestClient(app) as c:
        assert c.get("/api/v1/surveys/nope").status_code == 404
        assert c.post("/api/v1/surveys/nope/cancel").status_code == 404
        assert c.get("/api/v1/surveys/nope/events").status_code == 404
        assert c.get("/api/v1/surveys/nope/artifacts/review.md").status_code == 404


def test_lifecycle_sse_replay_last_event_id_keepalive_and_artifact_security(tmp_path):
    # initial_idle_s=0.35 guarantees >=0.3s with zero trace events emitted from task_fn
    # after the initial task_queued/task_started burst, so keepalive (0.05s) must fire
    # regardless of CPU speed (busy event streams legitimately never emit keepalive).
    app = build_app(
        tmp_path,
        task_fn=make_fake_task_fn(
            tmp_path / "outputs", n_papers=4, delay_per_paper=0.05, initial_idle_s=0.35
        ),
        service_options=fast_service_options(sse_keepalive_s=0.05, sse_poll_interval_s=0.02),
    )
    with TestClient(app) as c:
        r = c.post("/api/v1/surveys", json={"query": "graph evidence rag", "top_k": 4, "no_llm": True})
        assert r.status_code == 202
        tid = r.json()["task_id"]

        # Stream raw SSE via stream context to also observe keepalive frames while running.
        raw_chunks = []
        with c.stream("GET", f"/api/v1/surveys/{tid}/events") as sr:
            assert sr.status_code == 200
            assert "text/event-stream" in sr.headers["content-type"]
            assert sr.headers.get("cache-control") == "no-cache"
            for chunk in sr.iter_text():
                raw_chunks.append(chunk)
        raw = "".join(raw_chunks)
        assert "event: task_end" in raw
        assert ": keepalive" in raw  # idle keepalive comments emitted during run
        # Verify server stream terminates by EOF without client abort (reached here cleanly).

        final = wait_for_terminal(c, tid)
        assert final["status"] == "succeeded"
        assert final["result"]["active_claims"] == 4
        assert final["artifact_urls"]["review.md"].endswith("/artifacts/review.md")

        # Parse SSE frames from a fresh replay request (task already terminal -> finite response).
        r_replay = c.get(f"/api/v1/surveys/{tid}/events")
        assert r_replay.status_code == 200
        frames = _parse_sse(r_replay.text)
        assert frames, "replay should contain persisted events"
        ids = [f["id"] for f in frames]
        assert ids == sorted(ids) and len(ids) == len(set(ids))  # strictly increasing, no duplicates
        assert frames[-1]["event"] == "task_end"

        # Last-Event-ID reconnect only returns events strictly after given ID.
        cut = ids[len(ids) // 2]
        r_resume = c.get(f"/api/v1/surveys/{tid}/events", headers={"Last-Event-ID": str(cut)})
        f_resume = _parse_sse(r_resume.text)
        assert f_resume
        assert all(f["id"] > cut for f in f_resume)
        assert f_resume[-1]["event"] == "task_end"

        # ?since= query parameter works identically.
        r_since = c.get(f"/api/v1/surveys/{tid}/events", params={"since": cut})
        assert all(f["id"] > cut for f in _parse_sse(r_since.text))

        # Whitelisted artifacts work; non-whitelisted & traversal blocked.
        r_md = c.get(f"/api/v1/surveys/{tid}/artifacts/review.md")
        assert r_md.status_code == 200 and "graph evidence rag" in r_md.text
        r_ev = c.get(f"/api/v1/surveys/{tid}/artifacts/evidence.jsonl")
        assert r_ev.status_code == 200 and len(r_ev.text.strip().splitlines()) == 4

        assert c.get(f"/api/v1/surveys/{tid}/artifacts/secret.txt").status_code == 400
        assert c.get(f"/api/v1/surveys/{tid}/artifacts/.env").status_code == 400
        assert c.get(f"/api/v1/surveys/{tid}/artifacts/..%2fsecret.txt").status_code in (400, 404)
        assert "TOP_SECRET_MARKER" not in c.get(f"/api/v1/surveys/{tid}/artifacts/secret.txt").text


def test_sse_keepalive_only_when_idle_with_fake_clock(monkeypatch):
    """Zero real sleep: keepalive fires at idle threshold and never between busy events."""

    # Scenario A: completely idle stream -> keepalive emitted at threshold, then drains task_end.
    clock = [0.0]

    class IdleQueue:
        def get(self, tid):
            return {"task_id": tid, "status": "running" if clock[0] < 0.35 else "succeeded"}

        def events_since(self, tid, after_id=0, limit=200):
            if clock[0] >= 0.35 and after_id < 1:
                return [{"id": 1, "event_type": "task_end", "created_at": 100.0, "data": {"status": "succeeded"}}]
            return []

    async def fake_sleep(dt):
        clock[0] += dt

    monkeypatch.setattr(api_module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(api_module.asyncio, "sleep", fake_sleep)

    async def collect_idle():
        return [
            frame
            async for frame in stream_survey_events(
                IdleQueue(), "t1", poll_s=0.04, keepalive_s=0.10
            )
        ]

    frames = asyncio.run(collect_idle())
    ka_indices = [i for i, f in enumerate(frames) if f.startswith(": keepalive")]
    assert len(ka_indices) == 2  # exactly t=0.12 and t=0.24 with keepalive_s=0.10, poll_s=0.04
    assert "event: task_end" in frames[-1]
    task_end_idx = next(i for i, f in enumerate(frames) if f.startswith("id: 1\n"))
    assert all(i < task_end_idx for i in ka_indices)

    # Scenario B: continuous event flow (each step 0.04s < keepalive_s 0.10s) -> zero keepalives.
    clock[0] = 0.0

    class BusyQueue:
        def __init__(self):
            self.sent = 0

        def get(self, tid):
            return {"task_id": tid, "status": "running" if self.sent < 5 else "succeeded"}

        def events_since(self, tid, after_id=0, limit=200):
            if self.sent < 5:
                self.sent += 1
                return [
                    {
                        "id": self.sent,
                        "event_type": "tool_call",
                        "created_at": 100.0,
                        "data": {"step": self.sent},
                    }
                ]
            if after_id < 6:
                return [{"id": 6, "event_type": "task_end", "created_at": 101.0, "data": {"status": "succeeded"}}]
            return []

    async def collect_busy():
        return [
            frame
            async for frame in stream_survey_events(
                BusyQueue(), "t2", poll_s=0.04, keepalive_s=0.10
            )
        ]

    bframes = asyncio.run(collect_busy())
    assert sum(1 for f in bframes if "event: tool_call" in f) == 5
    assert not any(f.startswith(": keepalive") for f in bframes)
    assert bframes[-1].startswith("id: 6\n") and "event: task_end" in bframes[-1]


def _parse_sse(text: str) -> list[dict]:
    out = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        ev = {"id": None, "event": "message", "data": None}
        data_lines = []
        for line in block.split("\n"):
            if not line or line.startswith(":"):
                continue
            if line.startswith("id:"):
                ev["id"] = int(line[3:].strip())
            elif line.startswith("event:"):
                ev["event"] = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
        if data_lines or ev["id"] is not None:
            ev["data"] = json.loads("\n".join(data_lines)) if data_lines else None
            out.append(ev)
    return out


def test_queued_and_running_cooperative_cancellation(tmp_path):
    app = build_app(
        tmp_path,
        task_fn=make_fake_task_fn(tmp_path / "outputs", n_papers=20, delay_per_paper=0.1),
        service_options=fast_service_options(service_workers=1),
    )
    with TestClient(app) as c:
        r1 = c.post("/api/v1/surveys", json={"query": "long task one", "top_k": 20, "no_llm": True})
        tid1 = r1.json()["task_id"]
        # Wait until task1 is running so worker-1 is occupied.
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if c.get(f"/api/v1/surveys/{tid1}").json()["status"] == "running":
                break
            time.sleep(0.01)

        # Submit task2 into queue while worker busy -> cancel immediately from queue.
        r2 = c.post("/api/v1/surveys", json={"query": "queued cancel me", "top_k": 5, "no_llm": True})
        tid2 = r2.json()["task_id"]
        rc2 = c.post(f"/api/v1/surveys/{tid2}/cancel")
        assert rc2.status_code == 200 and rc2.json()["status"] == "cancelled"
        time.sleep(0.2)
        t2_after = c.get(f"/api/v1/surveys/{tid2}").json()
        assert t2_after["status"] == "cancelled" and t2_after["attempts"] == 0  # never executed

        # Cancel running task1 -> cooperative checkpoint stop before finishing all 20 papers.
        rc1 = c.post(f"/api/v1/surveys/{tid1}/cancel")
        assert rc1.status_code == 200
        assert rc1.json()["cancel_requested"] is True
        t1_final = wait_for_terminal(c, tid1, timeout_s=6.0)
        assert t1_final["status"] == "cancelled"
        assert t1_final["result"]["cancelled"] is True
        assert t1_final["result"]["active_claims"] < 20  # stopped early at checkpoint
        # Partial review.md artifact still downloadable.
        assert c.get(f"/api/v1/surveys/{tid1}/artifacts/review.md").status_code == 200

        # Cancel on terminal task is an idempotent no-op.
        assert c.post(f"/api/v1/surveys/{tid2}/cancel").json()["status"] == "cancelled"


def _make_pdf_and_paper(tag: str, arxiv_id: str, pdf_root: Path):
    pdf_root = Path(pdf_root)
    pdf_root.mkdir(parents=True, exist_ok=True)
    lines = [
        "1 Introduction",
        f"We propose {tag}, a reusable evidence organization framework for scholarly review tasks.",
        "Our method constructs a provenance graph connecting each statement to its supporting passage.",
        f"We evaluate on {tag}Bench and SummEval datasets containing carefully annotated evidence pairs.",
        f"{tag} achieves 87.4% accuracy on held-out citation verification splits.",
        f"{tag} does not handle scanned PDFs that lack embedded text layers in noisy settings.",
    ]
    pdf_path = make_pdf(pdf_root / f"{arxiv_id}.pdf", [lines])
    pdf_bytes = Path(pdf_path).read_bytes()
    pdf_url = f"https://arxiv.org/pdf/{arxiv_id}"
    paper = Paper(
        paper_id=f"arxiv:{arxiv_id}", title=f"{tag} Evidence Paper",
        authors=["Test Author"], year=2026,
        abstract=f"{tag} abstract", abs_url=f"https://arxiv.org/abs/{arxiv_id}", pdf_url=pdf_url,
    )
    return pdf_bytes, paper, pdf_url


class KeywordSearcher:
    def __init__(self, mapping):
        self.mapping = mapping  # keyword -> Paper

    def search(self, query, max_results=None):
        for kw, p in self.mapping.items():
            if kw in query.lower():
                return SearchResult(query=query, papers=[p], total_found=1)
        p = next(iter(self.mapping.values()))
        return SearchResult(query=query, papers=[p], total_found=1)


def test_real_run_survey_pipeline_via_service_and_concurrent_isolation(tmp_path):
    pdf_a, paper_a, url_a = _make_pdf_and_paper("AlphaPilot", "2501.00001", tmp_path / "pdfsrc")
    pdf_b, paper_b, url_b = _make_pdf_and_paper("BetaPilot", "2501.00002", tmp_path / "pdfsrc")

    def pdf_handler(request):
        if str(request.url) == url_a:
            return httpx.Response(200, content=pdf_a)
        if str(request.url) == url_b:
            return httpx.Response(200, content=pdf_b)
        return httpx.Response(404)

    lims = load_limits(env={"PAPER_AGENT_REQUEST_INTERVAL_S": "0.05"})
    downloader = PdfDownloader(
        limits=lims,
        client=httpx.Client(transport=httpx.MockTransport(pdf_handler), follow_redirects=False),
        cache_root=tmp_path / "pdfcache",
    )
    searcher = KeywordSearcher({"alphatopic": paper_a, "betatopic": paper_b})
    app = create_app(
        task_db_path=tmp_path / "tasks.sqlite",
        out_root=tmp_path / "outputs",
        evidence_db_path=tmp_path / "ev.sqlite",
        pdf_cache_root=tmp_path / "pdfcache",
        limits=lims,
        service_options=fast_service_options(service_workers=2),
        searcher=searcher,
        downloader=downloader,
        enable_llm_cache=False,
        task_fn=None,  # run REAL run_survey + LangGraph + parse/extract/gate/reviewer
    )
    with TestClient(app) as c:
        ra = c.post("/api/v1/surveys", json={"query": "alphatopic evidence", "top_k": 2, "no_llm": True})
        rb = c.post("/api/v1/surveys", json={"query": "betatopic evidence", "top_k": 2, "no_llm": True})
        assert ra.status_code == 202 and rb.status_code == 202
        ta = wait_for_terminal(c, ra.json()["task_id"], timeout_s=30.0)
        tb = wait_for_terminal(c, rb.json()["task_id"], timeout_s=30.0)
        assert ta["status"] == "succeeded", ta
        assert tb["status"] == "succeeded", tb
        assert ta["run_id"] != tb["run_id"]  # isolated run directories
        assert ta["result"]["tokens_used"] == 0  # no_llm=True consumes 0 LLM tokens

        md_a = c.get(ta["artifact_urls"]["review.md"]).text
        md_b = c.get(tb["artifact_urls"]["review.md"]).text
        assert "AlphaPilot" in md_a and "BetaPilot" not in md_a
        assert "BetaPilot" in md_b and "AlphaPilot" not in md_b

        ev_a = c.get(ta["artifact_urls"]["evidence.jsonl"]).text
        assert "AlphaPilot" in ev_a and len(ev_a.strip().splitlines()) >= 5

        # Task output is isolated per task (paths in service DB are distinct and inside out_root).
        assert ta["artifact_urls"]["review.md"] != tb["artifact_urls"]["review.md"]


def test_metrics_counters_reflect_completed_tasks(tmp_path):
    app = build_app(tmp_path)
    with TestClient(app) as c:
        r = c.post("/api/v1/surveys", json={"query": "metrics check", "top_k": 2, "no_llm": True})
        tid = r.json()["task_id"]
        wait_for_terminal(c, tid)
        m = c.get("/metrics").text
        assert 'paper_agent_tasks_total{status="succeeded"} 1.0' in m
        assert 'paper_agent_tool_errors_total' in m or "paper_agent_cache_events_total" in m


def test_cli_serve_parser_registered():
    from paper_agent.cli import build_parser

    args = build_parser().parse_args(["serve", "--host", "127.0.0.1", "--port", "8123"])
    assert args.command == "serve" and args.host == "127.0.0.1" and args.port == 8123


def test_sse_stream_toctou_commit_between_polls_never_loses_task_end():
    """Deterministic regression for TOCTOU: commit lands right before get() sees status."""
    import asyncio
    from paper_agent.service.api import stream_survey_events

    committed_box = [False]
    state = {"gets": 0}
    call_order = []

    pre_events = [
        {"id": 1, "event_type": "task_queued", "data": {"task_id": "t1"}, "created_at": 1.0},
        {"id": 2, "event_type": "stage", "data": {"stage": "reader"}, "created_at": 2.0},
        {"id": 3, "event_type": "tool", "data": {"tool": "download_pdf"}, "created_at": 3.0},
    ]
    end_event = {"id": 4, "event_type": "task_end", "data": {"status": "succeeded"}, "created_at": 4.0}

    class FakeQueue:
        def get(self, tid):
            state["gets"] += 1
            call_order.append("get")
            # Simulate worker committing status+task_end in one transaction right
            # between our previous events_since() and this get().
            if state["gets"] >= 2:
                committed_box[0] = True
            return {"task_id": tid, "status": "succeeded" if committed_box[0] else "running"}

        def events_since(self, tid, after_id=0, limit=200):
            call_order.append("events_since")
            visible = (pre_events + [end_event]) if committed_box[0] else pre_events
            return [e for e in visible if e["id"] > after_id]

    fq = FakeQueue()

    async def is_disc():
        return False

    async def collect():
        out = []
        async for frame in stream_survey_events(
            fq, "t1", last_id=0, is_disconnected=is_disc,
            poll_s=0.0, keepalive_s=1000.0, max_stream_s=60.0,
        ):
            out.append(frame)
        return out

    frames = asyncio.run(collect())
    text = "".join(frames)
    assert "event: task_end" in text and "id: 4\n" in text
    assert "id: 1\n" in text and "id: 3\n" in text  # pre-existing events also delivered once
    # Each poll iteration reads get() BEFORE events_since().
    pairs = list(zip(call_order[0::2], call_order[1::2]))
    assert all(p == ("get", "events_since") for p in pairs)

    # Also verify Last-Event-ID already past task_end closes immediately with empty body.
    committed_box[0] = True
    state["gets"] = 5
    call_order.clear()
    async def collect_empty():
        out = []
        async for frame in stream_survey_events(fq, "t1", last_id=99, is_disconnected=is_disc):
            out.append(frame)
        return out
    assert asyncio.run(collect_empty()) == []

