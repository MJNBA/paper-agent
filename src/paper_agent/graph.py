"""Four-role orchestration on LangGraph.

planner -> searcher -> reader -> synthesizer -> reviewer
  -> (flagged & filter_rounds < cap) demote (filter claims + re-render) -> synthesizer -> reviewer ...
  -> finalize (forced demotion after cap; final re-render of ALL outputs)

Important semantics: the loop demotes/REMOVES flagged claims from the active set
and deterministically re-renders review.md / comparison.csv / papers.bib with
``synthesize_review``. It does NOT ask an LLM to rewrite claim text. Legacy field
names ``rewrite_rounds`` / ``max_reviewer_rewrites`` are kept as compatibility
aliases of ``filter_rounds`` / filter-pass cap.

Budget guards stop expansion and disclose truncation. Every tool call is traced
with its role; steps reported in SurveyResult equal the number of ``tool_call``
records in trace.jsonl. P0 additions:
- extraction_tokens vs review_tokens (sum == tokens_used),
- source_errors from partial multi-source search failures disclosed & traced,
- rejected.jsonl persisted alongside evidence.jsonl,
- reader injection hook for controlled same-candidate ablations.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Literal, TypedDict

from langgraph.graph import END, START, StateGraph

from . import __version__
from .agents.reader import ReaderRole
from .agents.reviewer import Reviewer
from .config import Limits, LLMConfig, load_limits, load_llm_config
from .store import EvidenceStore, write_evidence_jsonl
from .tools.compare import compare_papers
from .tools.schemas import Claim, Paper, ToolError, Verdict
from .tools.search_multi import MultiSourceSearcher
from .tools.synthesize import synthesize_review
from .trace import TraceLogger


class SurveyState(TypedDict, total=False):
    query: str
    papers: list
    claims: list
    demoted: list
    parsed_map: dict
    verdicts: list
    last_verdicts: list
    filter_rounds: int
    rewrite_rounds: int  # compatibility alias == filter_rounds
    review_md: str
    bib_text: str
    comparison_csv: str
    conclusion_ids: list
    paper_errors: dict
    source_errors: dict
    rejected: list
    extraction_tokens: int
    review_tokens: int
    tokens_used: int
    truncated: bool
    error: object
    steps: int
    cancelled: bool


@dataclass
class SurveyResult:
    run_id: str
    out_dir: Path
    papers: list = field(default_factory=list)
    claims: list = field(default_factory=list)
    verdicts: list = field(default_factory=list)
    demoted: list = field(default_factory=list)
    rewrite_rounds: int = 0
    steps: int = 0
    tokens_used: int = 0
    latency_s: float = 0.0
    truncated: bool = False
    error: ToolError | None = None
    paths: dict = field(default_factory=dict)
    paper_errors: dict = field(default_factory=dict)
    # --- P0 additions (appended to preserve positional construction) ---
    filter_rounds: int = 0
    extraction_tokens: int = 0
    review_tokens: int = 0
    source_errors: dict = field(default_factory=dict)
    # P2 service addition (appended with default for positional compatibility):
    cancelled: bool = False


def _as_json_line(obj) -> str:
    if hasattr(obj, "model_dump_json"):
        return obj.model_dump_json()
    if isinstance(obj, str):
        return obj
    return json.dumps(obj, ensure_ascii=False)


def run_survey(
    query: str,
    out_root: Path = Path("outputs/paper-agent"),
    limits: Limits | None = None,
    searcher=None,
    downloader=None,
    llm_config: LLMConfig | None = None,
    llm_client=None,
    db_path: Path | None = None,
    reviewer=None,
    monotonic=time.monotonic,
    papers_override: list[Paper] | None = None,
    top_k: int | None = None,
    reader=None,
    circuit_breaker=None,
    llm_cache=None,
    runtime_options=None,
    host_limiter=None,
    cancel_check: Callable[[], bool] | None = None,
    trace_listener=None,
) -> SurveyResult:
    limits = limits or load_limits()
    llm_config = llm_config if llm_config is not None else load_llm_config()
    if circuit_breaker is None and llm_config.enabled:
        from .llm_runtime import CircuitBreaker

        circuit_breaker = CircuitBreaker(
            failure_threshold=limits.llm_circuit_failure_threshold,
            cooldown_s=limits.llm_circuit_cooldown_s,
        )
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    out_dir = Path(out_root) / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    logger = TraceLogger(out_dir / "trace.jsonl", run_id=run_id, listener=trace_listener)
    searcher = searcher or MultiSourceSearcher(limits=limits, host_limiter=host_limiter)
    db_path = Path(db_path) if db_path else Path(".cache/evidence.sqlite")
    reader = reader if reader is not None else ReaderRole(
        downloader=downloader, llm_config=llm_config, limits=limits,
        llm_client=llm_client, db_path=db_path,
        circuit_breaker=circuit_breaker, llm_cache=llm_cache,
        runtime_options=runtime_options, host_limiter=host_limiter,
    )
    reviewer = reviewer or Reviewer(
        llm_config=llm_config, llm_client=llm_client, limits=limits,
        circuit_breaker=circuit_breaker, llm_cache=llm_cache,
        runtime_options=runtime_options,
    )
    store = EvidenceStore(db_path)
    start = monotonic()
    steps = [0]

    def trace_tool(tool, args, t0, n, err=None, role=None):
        logger.log_tool(tool, args, (time.perf_counter() - t0) * 1000, n, err, role=role)
        steps[0] += 1

    def budget_exceeded(tokens_used: int) -> bool:
        return (monotonic() - start) > limits.run_budget_s or tokens_used > limits.run_budget_tokens

    def planner(state: SurveyState):
        logger.log("run_start", mode="survey", query=query, agent=f"graph@v{__version__}",
                   llm_enabled=llm_config.enabled, llm_model=llm_config.model)
        return {"papers": [], "claims": [], "demoted": [], "parsed_map": {}, "verdicts": [],
                "last_verdicts": [], "filter_rounds": 0, "rewrite_rounds": 0,
                "paper_errors": {}, "source_errors": {}, "rejected": [],
                "extraction_tokens": 0, "review_tokens": 0, "tokens_used": 0,
                "truncated": False, "error": None, "steps": 0}

    def searcher_node(state: SurveyState):
        logger.log("role_start", role="searcher")
        t0 = time.perf_counter()
        source_errors: dict[str, str] = {}
        if papers_override is not None:
            papers = list(papers_override)
            err = None
            logger.log("searcher_override", count=len(papers))
        else:
            res = searcher.search(query, max_results=top_k or limits.search_top_k)
            papers, err = res.papers, res.error
            for src, e in (getattr(res, "source_errors", None) or {}).items():
                source_errors[str(src)] = e.type if hasattr(e, "type") else str(e)
        trace_tool("search_papers", {"query": query, "sources": ["arxiv", "openalex"],
                                     "source_errors": source_errors}, t0,
                   len(papers), err.type if err else None, role="searcher")
        if source_errors:
            logger.log("source_degraded", source_errors=source_errors)
        with (out_dir / "papers.jsonl").open("w", encoding="utf-8") as fh:
            for p in papers:
                fh.write(p.model_dump_json() + "\n")
        logger.log("role_end", role="searcher", papers=len(papers), source_errors=source_errors)
        if err is not None and not papers:
            return {"papers": [], "error": err, "source_errors": source_errors}
        return {"papers": papers[: limits.max_candidates], "source_errors": source_errors}

    def reader_node(state: SurveyState):
        logger.log("role_start", role="reader")
        claims = list(state.get("claims", []))
        parsed_map = dict(state.get("parsed_map", {}))
        paper_errors = dict(state.get("paper_errors", {}))
        rejected = list(state.get("rejected", []))
        ext_tokens = state.get("extraction_tokens", 0)
        rev_tokens = state.get("review_tokens", 0)
        truncated = state.get("truncated", False)
        cancelled = state.get("cancelled", False)
        if budget_exceeded(ext_tokens + rev_tokens):
            truncated = True
            logger.log("budget_truncated", where="reader_start")
        for paper in state["papers"][: limits.max_deep_read]:
            if not cancelled and cancel_check is not None and cancel_check():
                cancelled = True
                logger.log("run_cancelled", where="reader", paper_id=paper.paper_id,
                           completed_papers=len(parsed_map))
                break
            if not cancelled and (truncated or budget_exceeded(ext_tokens + rev_tokens)):
                truncated = True
                logger.log("budget_truncated", where="reader", paper_id=paper.paper_id)
                break
            outcome = reader.read(paper, trace=trace_tool)
            if outcome.error is not None:
                paper_errors[paper.paper_id] = outcome.error
            if outcome.parsed is not None:
                parsed_map[paper.paper_id] = outcome.parsed
            claims.extend(outcome.claims)
            rejected.extend(outcome.rejected)
            u_tokens = (outcome.llm_usage or {}).get("total_tokens", 0) or 0
            ext_tokens += u_tokens
            if outcome.llm_usage or u_tokens:
                logger.log("llm_usage", stage="extract", paper_id=paper.paper_id,
                           total_tokens=u_tokens, cache_hits=(outcome.llm_usage or {}).get("cache_hits", 0) if isinstance(outcome.llm_usage, dict) else 0,
                           usage=outcome.llm_usage)
        logger.log("role_end", role="reader", claims=len(claims), rejected=len(rejected), truncated=truncated)
        return {"claims": claims, "parsed_map": parsed_map, "paper_errors": paper_errors,
                "rejected": rejected, "extraction_tokens": ext_tokens,
                "tokens_used": ext_tokens + rev_tokens, "truncated": truncated,
                "cancelled": cancelled}

    def _review_notes(state: SurveyState) -> str:
        notes = ""
        if state.get("cancelled"):
            notes += "\n> 注：任务被主动取消（合作式取消在检查点生效），以下为取消时已完成的阶段性产物，不代表完整综述。\n"
        if state.get("truncated"):
            notes += "\n> 注：运行预算超限，扩展已截断（截断位置见 trace 的 budget_truncated 事件）。\n"
        if state.get("source_errors"):
            notes += "\n> 检索源部分降级：" + "；".join(
                f"{src}（{err_type}）" for src, err_type in state["source_errors"].items()
            ) + "（已保留其余可用来源结果）。\n"
        if state.get("paper_errors"):
            notes += "\n> 诚实失败：" + "；".join(
                f"{pid}（{e.type if hasattr(e, 'type') else e}）" for pid, e in state["paper_errors"].items()
            ) + "\n"
        return notes

    def _render_all(state: SurveyState, claims: list, demoted: list, role_phase: str):
        t0 = time.perf_counter()
        papers = state["papers"]
        syn = synthesize_review(query, papers, claims, demoted)
        # Only ACTIVE claims participate in comparison & dataset-context matching:
        # demoted items must never turn another metric into "comparable".
        comp = compare_papers(claims, papers)
        review_md = syn.review_md + _review_notes(state)
        (out_dir / "review.md").write_text(review_md, encoding="utf-8")
        (out_dir / "comparison.csv").write_text(comp.csv_text, encoding="utf-8")
        (out_dir / "papers.bib").write_text(syn.bib_text, encoding="utf-8")
        trace_tool("compare_papers", {"claims": len(claims), "demoted": len(demoted), "phase": role_phase}, t0, len(comp.rows), role="synthesizer")
        t1 = time.perf_counter()
        trace_tool("write_review", {"conclusions": len(syn.conclusion_ids), "phase": role_phase}, t1, 1, role="synthesizer")
        return {"review_md": review_md, "bib_text": syn.bib_text,
                "comparison_csv": comp.csv_text, "conclusion_ids": syn.conclusion_ids}

    def synthesizer_node(state: SurveyState):
        logger.log("role_start", role="synthesizer")
        out = _render_all(state, state["claims"], state["demoted"], "synthesize")
        logger.log("role_end", role="synthesizer", conclusions=len(out["conclusion_ids"]))
        return out

    def reviewer_node(state: SurveyState):
        logger.log("role_start", role="reviewer")
        ext_tokens = state.get("extraction_tokens", 0)
        rev_tokens = state.get("review_tokens", 0)
        if state.get("cancelled") or (cancel_check is not None and cancel_check()):
            logger.log("run_cancelled", where="reviewer", round=state.get("filter_rounds", 0))
            return {"last_verdicts": [], "cancelled": True, "tokens_used": ext_tokens + rev_tokens}
        if budget_exceeded(ext_tokens + rev_tokens):
            logger.log("budget_truncated", where="reviewer", claims=len(state.get("claims", [])))
            return {"last_verdicts": [], "tokens_used": ext_tokens + rev_tokens, "truncated": True}
        t0 = time.perf_counter()
        rnd = state.get("filter_rounds", 0)
        result = reviewer.review(state["claims"], state["parsed_map"], round=rnd)
        verdicts = state.get("verdicts", []) + result.verdicts
        u_tokens = (result.llm_usage or {}).get("total_tokens", 0) or 0
        rev_tokens += u_tokens
        tokens = ext_tokens + rev_tokens
        sem_n = sum(1 for v in result.verdicts if v.semantic_checked)
        trace_tool("reviewer", {"round": rnd, "claims": len(state["claims"]),
                                "llm_attempts": getattr(result, "llm_attempts", 0),
                                "semantic_checked": sem_n}, t0,
                   len(result.verdicts), result.llm_error.type if result.llm_error else None, role="reviewer")
        if result.llm_usage or u_tokens:
            logger.log("llm_usage", stage="review", round=rnd, total_tokens=u_tokens,
                       cache_hits=(result.llm_usage or {}).get("cache_hits", 0) if isinstance(result.llm_usage, dict) else 0,
                       semantic_checked=sem_n, usage=result.llm_usage)
        store.add_verdicts(result.verdicts)
        logger.log("role_end", role="reviewer", round=rnd,
                   flagged=sum(1 for v in result.verdicts if v.action != "pass"),
                   semantic_checked=sem_n)
        return {"verdicts": verdicts, "last_verdicts": result.verdicts,
                "review_tokens": rev_tokens, "tokens_used": tokens}

    def route(state: SurveyState) -> Literal["demote", "finalize"]:
        if state.get("cancelled"):
            return "finalize"
        flagged = [v for v in state.get("last_verdicts", []) if v.action != "pass"]
        if flagged and state.get("filter_rounds", 0) < limits.max_reviewer_rewrites:
            return "demote"
        return "finalize"

    def demote_node(state: SurveyState):
        """Filter/demote flagged claims out of active set; re-render next node (no LLM rewrite)."""
        flagged_ids = {v.claim_id for v in state["last_verdicts"] if v.action != "pass"}
        claims = [c for c in state["claims"] if c.claim_id not in flagged_ids]
        demoted = state["demoted"] + [c for c in state["claims"] if c.claim_id in flagged_ids]
        rnd = state.get("filter_rounds", 0) + 1
        logger.log("rewrite", operation="filter_demote", round=rnd, filter_round=rnd, demoted=len(flagged_ids))
        return {"claims": claims, "demoted": demoted, "filter_rounds": rnd, "rewrite_rounds": rnd}

    def finalize_node(state: SurveyState):
        claims, demoted = list(state["claims"]), list(state["demoted"])
        flagged_ids = {v.claim_id for v in state.get("last_verdicts", []) if v.action != "pass"}
        if flagged_ids:  # filter-pass cap reached: forced demotion of remaining flagged claims
            demoted = demoted + [c for c in claims if c.claim_id in flagged_ids]
            claims = [c for c in claims if c.claim_id not in flagged_ids]
            logger.log("forced_demotion", count=len(flagged_ids))
        # Always render ALL artifacts from the final active/demoted sets so
        # review.md and comparison.csv (active-only) reflect final state.
        # (papers.bib is paper-level metadata, independent of claim filtering.)
        syn_fields = _render_all(state, claims, demoted, "finalize")
        write_evidence_jsonl(out_dir / "evidence.jsonl", claims)
        with (out_dir / "review_report.jsonl").open("w", encoding="utf-8") as fh:
            for v in state["verdicts"]:
                fh.write(v.model_dump_json() + "\n")
        with (out_dir / "rejected.jsonl").open("w", encoding="utf-8") as fh:
            for r in state.get("rejected", []):
                fh.write(_as_json_line(r) + "\n")
        latency = monotonic() - start
        is_cancelled = bool(state.get("cancelled", False))
        logger.log("run_end", status=("cancelled" if is_cancelled else ("error" if state.get("error") else "ok")),
                   cancelled=is_cancelled,
                   claims=len(claims), demoted=len(demoted),
                   filter_rounds=state.get("filter_rounds", 0), rewrite_rounds=state.get("rewrite_rounds", 0),
                   steps=steps[0], tokens_used=state["tokens_used"],
                   extraction_tokens=state.get("extraction_tokens", 0),
                   review_tokens=state.get("review_tokens", 0),
                   rejected_gate=len(state.get("rejected", [])),
                   source_errors=state.get("source_errors", {}),
                   latency_s=round(latency, 2),
                   truncated=state.get("truncated", False))
        return {"claims": claims, "demoted": demoted, "cancelled": is_cancelled, **syn_fields}

    builder = StateGraph(SurveyState)
    builder.add_node("planner", planner)
    builder.add_node("searcher", searcher_node)
    builder.add_node("reader", reader_node)
    builder.add_node("synthesizer", synthesizer_node)
    builder.add_node("reviewer", reviewer_node)
    builder.add_node("demote", demote_node)
    builder.add_node("finalize", finalize_node)
    builder.add_edge(START, "planner")
    builder.add_edge("planner", "searcher")
    builder.add_edge("searcher", "reader")
    builder.add_edge("reader", "synthesizer")
    builder.add_edge("synthesizer", "reviewer")
    builder.add_conditional_edges("reviewer", route, {"demote": "demote", "finalize": "finalize"})
    builder.add_edge("demote", "synthesizer")
    builder.add_edge("finalize", END)
    graph = builder.compile()
    try:
        final = graph.invoke({"query": query}, config={"recursion_limit": 50})
    finally:
        store.close()

    paths = {
        "review": out_dir / "review.md",
        "comparison": out_dir / "comparison.csv",
        "bib": out_dir / "papers.bib",
        "evidence": out_dir / "evidence.jsonl",
        "papers": out_dir / "papers.jsonl",
        "review_report": out_dir / "review_report.jsonl",
        "trace": out_dir / "trace.jsonl",
        "rejected": out_dir / "rejected.jsonl",
    }
    filt = final.get("filter_rounds", 0)
    return SurveyResult(
        run_id=run_id, out_dir=out_dir, papers=final["papers"], claims=final["claims"],
        verdicts=final["verdicts"], demoted=final["demoted"],
        rewrite_rounds=filt, filter_rounds=filt,
        steps=steps[0], tokens_used=final["tokens_used"], latency_s=round(monotonic() - start, 2),
        truncated=final.get("truncated", False), error=final.get("error"), paths=paths,
        paper_errors=final.get("paper_errors", {}),
        extraction_tokens=final.get("extraction_tokens", 0),
        review_tokens=final.get("review_tokens", 0),
        source_errors=final.get("source_errors", {}),
        cancelled=bool(final.get("cancelled", False)),
    )
