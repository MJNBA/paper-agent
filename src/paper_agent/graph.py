"""Four-role orchestration on LangGraph (manual §3, M3).

planner -> searcher -> reader -> synthesizer -> reviewer
  -> (flagged & rewrites < cap) demote -> synthesizer -> reviewer ...
  -> finalize (forced demotion after cap, manual §3.5)

Budget guards (time/tokens) stop expansion and disclose truncation. Every
tool call is traced with its role. M1/M2 single-agent paths stay untouched.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal, TypedDict

from langgraph.graph import END, START, StateGraph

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
    rewrite_rounds: int
    review_md: str
    bib_text: str
    comparison_csv: str
    conclusion_ids: list
    paper_errors: dict
    tokens_used: int
    truncated: bool
    error: object
    steps: int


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
) -> SurveyResult:
    limits = limits or load_limits()
    llm_config = llm_config if llm_config is not None else load_llm_config()
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    out_dir = Path(out_root) / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    logger = TraceLogger(out_dir / "trace.jsonl", run_id=run_id)
    searcher = searcher or MultiSourceSearcher(limits=limits)
    db_path = Path(db_path) if db_path else Path(".cache/evidence.sqlite")
    reader = ReaderRole(downloader=downloader, llm_config=llm_config, limits=limits,
                        llm_client=llm_client, db_path=db_path)
    reviewer = reviewer or Reviewer(llm_config=llm_config, llm_client=llm_client, limits=limits)
    store = EvidenceStore(db_path)
    start = monotonic()
    steps = [0]

    def trace_tool(tool, args, t0, n, err=None, role=None):
        logger.log_tool(tool, args, (time.perf_counter() - t0) * 1000, n, err, role=role)
        steps[0] += 1

    def budget_exceeded(tokens_used: int) -> bool:
        return (monotonic() - start) > limits.run_budget_s or tokens_used > limits.run_budget_tokens

    def planner(state: SurveyState):
        logger.log("run_start", mode="survey", query=query, agent="graph@v1.0.0",
                   llm_enabled=llm_config.enabled, llm_model=llm_config.model)
        return {"papers": [], "claims": [], "demoted": [], "parsed_map": {}, "verdicts": [],
                "last_verdicts": [], "rewrite_rounds": 0, "paper_errors": {}, "tokens_used": 0,
                "truncated": False, "error": None, "steps": 0}

    def searcher_node(state: SurveyState):
        logger.log("role_start", role="searcher")
        t0 = time.perf_counter()
        if papers_override is not None:
            papers = list(papers_override)
            err = None
            logger.log("searcher_override", count=len(papers))
        else:
            res = searcher.search(query, max_results=top_k or limits.search_top_k)
            papers, err = res.papers, res.error
        trace_tool("search_papers", {"query": query, "sources": ["arxiv", "openalex"]}, t0,
                   len(papers), err.type if err else None, role="searcher")
        with (out_dir / "papers.jsonl").open("w", encoding="utf-8") as fh:
            for p in papers:
                fh.write(p.model_dump_json() + "\n")
        logger.log("role_end", role="searcher", papers=len(papers))
        if err is not None and not papers:
            return {"papers": [], "error": err}
        return {"papers": papers[: limits.max_candidates]}

    def reader_node(state: SurveyState):
        logger.log("role_start", role="reader")
        claims = list(state.get("claims", []))
        parsed_map = dict(state.get("parsed_map", {}))
        paper_errors = dict(state.get("paper_errors", {}))
        tokens = state.get("tokens_used", 0)
        truncated = state.get("truncated", False)
        if budget_exceeded(tokens):
            truncated = True
            logger.log("budget_truncated", where="reader_start")
        for paper in state["papers"][: limits.max_deep_read]:
            if truncated or budget_exceeded(tokens):
                truncated = True
                logger.log("budget_truncated", where="reader", paper_id=paper.paper_id)
                break
            outcome = reader.read(paper, trace=trace_tool)
            if outcome.error is not None:
                paper_errors[paper.paper_id] = outcome.error
            if outcome.parsed is not None:
                parsed_map[paper.paper_id] = outcome.parsed
            claims.extend(outcome.claims)
            tokens += (outcome.llm_usage or {}).get("total_tokens", 0) or 0
        logger.log("role_end", role="reader", claims=len(claims), truncated=truncated)
        return {"claims": claims, "parsed_map": parsed_map, "paper_errors": paper_errors,
                "tokens_used": tokens, "truncated": truncated}

    def _review_notes(state: SurveyState) -> str:
        notes = ""
        if state.get("truncated"):
            notes += "\n> 注：运行预算超限，扩展已截断（截断位置见 trace 的 budget_truncated 事件）。\n"
        if state.get("paper_errors"):
            notes += "\n> 诚实失败：" + "；".join(
                f"{pid}（{e.type}）" for pid, e in state["paper_errors"].items()
            ) + "\n"
        return notes

    def synthesizer_node(state: SurveyState):
        logger.log("role_start", role="synthesizer")
        t0 = time.perf_counter()
        papers, claims, demoted = state["papers"], state["claims"], state["demoted"]
        syn = synthesize_review(query, papers, claims, demoted)
        comp = compare_papers(claims + demoted, papers)
        review_md = syn.review_md + _review_notes(state)
        (out_dir / "review.md").write_text(review_md, encoding="utf-8")
        (out_dir / "comparison.csv").write_text(comp.csv_text, encoding="utf-8")
        (out_dir / "papers.bib").write_text(syn.bib_text, encoding="utf-8")
        trace_tool("compare_papers", {"claims": len(claims) + len(demoted)}, t0, len(comp.rows), role="synthesizer")
        trace_tool("write_review", {"conclusions": len(syn.conclusion_ids)}, t0, 1, role="synthesizer")
        logger.log("role_end", role="synthesizer", conclusions=len(syn.conclusion_ids))
        return {"review_md": review_md, "bib_text": syn.bib_text,
                "comparison_csv": comp.csv_text, "conclusion_ids": syn.conclusion_ids}

    def reviewer_node(state: SurveyState):
        logger.log("role_start", role="reviewer")
        t0 = time.perf_counter()
        rnd = state.get("rewrite_rounds", 0)
        result = reviewer.review(state["claims"], state["parsed_map"], round=rnd)
        verdicts = state.get("verdicts", []) + result.verdicts
        tokens = state.get("tokens_used", 0) + ((result.llm_usage or {}).get("total_tokens", 0) or 0)
        trace_tool("reviewer", {"round": rnd, "claims": len(state["claims"])}, t0,
                   len(result.verdicts), result.llm_error.type if result.llm_error else None, role="reviewer")
        store.add_verdicts(result.verdicts)
        logger.log("role_end", role="reviewer", round=rnd,
                   flagged=sum(1 for v in result.verdicts if v.action != "pass"))
        return {"verdicts": verdicts, "last_verdicts": result.verdicts, "tokens_used": tokens}

    def route(state: SurveyState) -> Literal["demote", "finalize"]:
        flagged = [v for v in state.get("last_verdicts", []) if v.action != "pass"]
        if flagged and state.get("rewrite_rounds", 0) < limits.max_reviewer_rewrites:
            return "demote"
        return "finalize"

    def demote_node(state: SurveyState):
        flagged_ids = {v.claim_id for v in state["last_verdicts"] if v.action != "pass"}
        claims = [c for c in state["claims"] if c.claim_id not in flagged_ids]
        demoted = state["demoted"] + [c for c in state["claims"] if c.claim_id in flagged_ids]
        rnd = state["rewrite_rounds"] + 1
        logger.log("rewrite", round=rnd, demoted=len(flagged_ids))
        return {"claims": claims, "demoted": demoted, "rewrite_rounds": rnd}

    def finalize_node(state: SurveyState):
        claims, demoted = state["claims"], state["demoted"]
        flagged_ids = {v.claim_id for v in state.get("last_verdicts", []) if v.action != "pass"}
        if flagged_ids:  # rewrite cap reached: forced demotion (manual §3.5)
            demoted = demoted + [c for c in claims if c.claim_id in flagged_ids]
            claims = [c for c in claims if c.claim_id not in flagged_ids]
            logger.log("forced_demotion", count=len(flagged_ids))
            syn = synthesize_review(query, state["papers"], claims, demoted)
            (out_dir / "review.md").write_text(syn.review_md + _review_notes(state), encoding="utf-8")
        write_evidence_jsonl(out_dir / "evidence.jsonl", claims)
        with (out_dir / "review_report.jsonl").open("w", encoding="utf-8") as fh:
            for v in state["verdicts"]:
                fh.write(v.model_dump_json() + "\n")
        latency = monotonic() - start
        logger.log("run_end", status="error" if state.get("error") else "ok",
                   claims=len(claims), demoted=len(demoted), rewrite_rounds=state["rewrite_rounds"],
                   steps=steps[0], tokens_used=state["tokens_used"], latency_s=round(latency, 2),
                   truncated=state.get("truncated", False))
        return {"claims": claims, "demoted": demoted}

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
    final = graph.invoke({"query": query}, config={"recursion_limit": 50})
    store.close()

    paths = {
        "review": out_dir / "review.md",
        "comparison": out_dir / "comparison.csv",
        "bib": out_dir / "papers.bib",
        "evidence": out_dir / "evidence.jsonl",
        "papers": out_dir / "papers.jsonl",
        "review_report": out_dir / "review_report.jsonl",
        "trace": out_dir / "trace.jsonl",
    }
    return SurveyResult(
        run_id=run_id, out_dir=out_dir, papers=final["papers"], claims=final["claims"],
        verdicts=final["verdicts"], demoted=final["demoted"], rewrite_rounds=final["rewrite_rounds"],
        steps=steps[0], tokens_used=final["tokens_used"], latency_s=round(monotonic() - start, 2),
        truncated=final.get("truncated", False), error=final.get("error"), paths=paths,
        paper_errors=final.get("paper_errors", {}),
    )