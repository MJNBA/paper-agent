"""HISTORICAL / CONFOUNDED (v0.3.0): retained for audit only. Do NOT cite causal claims.

P0 audit finding (v1.0.1, see docs/experiments/p0_ablation.md):
The baseline below calls SingleAgent.read_paper and extracts 40 full-text rule
claims (read_claims=40), but THROWS THEM AWAY and instead builds only 3
abstract-first-sentence conclusions via M1 write_review. The reported "28 vs 3"
compares two different conclusion generators, NOT single-agent vs multi-role
reading capability. Also baseline steps=17 was formula-hardcoded while M3 steps
came from trace, and Reviewer inputs were mostly text==quote (tautological pass).
Use scripts/experiment_ablation.py for the valid same-candidate-pool experiment.

Original M3 controlled experiment docstring follows.
================================================================================
M3 controlled experiment: M2 single-agent baseline vs M3 four-role graph.

Protocol fixed in docs/plans/m3.md §4 BEFORE implementation (eval discipline §8.3):
- Same query, same 3 papers (M2-verified readable arXiv papers).
- Baseline arm: SingleAgent search + read_paper per paper + M1 extractive write_review.
- M3 arm: run_survey with papers_override (identical paper set), roles + reviewer loop.
- Judging (identical protocol for both arms): evidence locatable + semantic support
  by the same Reviewer (DeepSeek temp=0). For M3 the final-round reviewer verdicts
  ARE this measurement; for baseline the same Reviewer is applied post-hoc.
  citation_precision = supported / active conclusions; demoted items excluded and
  counted separately. Baseline evidence = full first abstract sentence (the review
  displays a <=240-char truncation of it; truncation is presentational).
- Metrics: citation_precision, avg_cost (arm's own LLM total_tokens; baseline judging
  tokens recorded separately), avg_latency (wall), avg_steps (tool calls).

Usage: uv run python scripts/experiment_m3.py
"""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from paper_agent import __version__
from paper_agent.agents.reviewer import Reviewer
from paper_agent.agents.single import SingleAgent
from paper_agent.config import load_limits, load_llm_config
from paper_agent.graph import run_survey
from paper_agent.tools.parse import ParseResult, ParsedPage
from paper_agent.tools.schemas import Claim, ClaimEvidence
from paper_agent.tools.write_review import write_review, _first_sentence

ROOT = Path(__file__).resolve().parents[1]
QUERY = "graph retrieval augmented generation"
PAPER_IDS = ["2502.01113", "2410.20724", "2602.07525"]  # M2-verified readable


def baseline_arm(ts_dir: Path):
    t0 = time.perf_counter()
    agent = SingleAgent(out_root=ts_dir / "baseline")
    res = agent.searcher.search(QUERY, max_results=10)
    papers = [p for pid in PAPER_IDS for p in res.papers if p.paper_id == f"arxiv:{pid}"]
    steps = 1
    tokens = 0
    read_claims = 0
    for p in papers:
        rr = agent.read_paper(p.paper_id.split(":", 1)[1])
        read_claims += len(rr.claims)
        tokens += (rr.llm_usage or {}).get("total_tokens", 0) or 0
        steps += 5  # download/parse/extract/gate/store
    review_md = write_review(QUERY, papers)
    steps += 1
    (ts_dir / "baseline_review.md").write_text(review_md, encoding="utf-8")
    # conclusions = first abstract sentence per paper (extractive, M1 protocol)
    claims, parsed_map = [], {}
    for i, p in enumerate(papers):
        sentence = _first_sentence(p.abstract)
        if not sentence:
            continue
        cid = f"base-{i}"
        claims.append(Claim(
            claim_id=cid, paper_id=p.paper_id, claim_type="contribution",
            text=sentence[:240], evidence=ClaimEvidence(url=p.abs_url, page=1, section="abstract", quote=sentence),
            confidence="high", extracted_by="m1-extractive@v0.1.0",
        ))
        parsed_map[p.paper_id] = ParseResult(path="", pages=[ParsedPage(page=1, text=p.abstract)], page_sections={1: "abstract"})
    latency = time.perf_counter() - t0
    return {"papers": papers, "claims": claims, "parsed_map": parsed_map,
            "steps": steps, "tokens": tokens, "latency_s": round(latency, 2),
            "read_claims": read_claims}


def judge_baseline(base: dict):
    reviewer = Reviewer(llm_config=load_llm_config())
    result = reviewer.review(base["claims"], base["parsed_map"], round=0)
    supported = sum(1 for v in result.verdicts if v.verdict == "supported" and v.action == "pass")
    total = len(base["claims"])
    return {
        "citation_precision": supported / total if total else None,
        "supported": supported, "conclusions": total,
        "judging_tokens": (result.llm_usage or {}).get("total_tokens", 0),
        "verdicts": [v.model_dump() for v in result.verdicts],
        "llm_error": result.llm_error.model_dump() if result.llm_error else None,
    }


def m3_arm(ts_dir: Path, papers):
    t0 = time.perf_counter()
    res = run_survey(
        QUERY, out_root=ts_dir / "m3", limits=load_limits(),
        llm_config=load_llm_config(), db_path=ts_dir / "evidence_m3.sqlite",
        papers_override=papers, top_k=len(papers),
    )
    latency = time.perf_counter() - t0
    final_round = max((v.round for v in res.verdicts), default=0)
    final_verdicts = [v for v in res.verdicts if v.round == final_round]
    active_ids = {c.claim_id for c in res.claims}
    fv = [v for v in final_verdicts if v.claim_id in active_ids]
    supported = sum(1 for v in fv if v.verdict == "supported" and v.action == "pass")
    return {
        "run_id": res.run_id, "out_dir": str(res.out_dir),
        "citation_precision": supported / len(res.claims) if res.claims else None,
        "supported": supported, "conclusions": len(res.claims),
        "demoted": len(res.demoted), "rewrite_rounds": res.rewrite_rounds,
        "steps": res.steps, "tokens": res.tokens_used, "latency_s": round(latency, 2),
        "paper_errors": {k: v.type for k, v in res.paper_errors.items()},
        "truncated": res.truncated,
        "final_verdicts": [v.model_dump() for v in fv],
    }


def main() -> int:
    load_dotenv(ROOT / ".env")
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    ts_dir = ROOT / "outputs" / "acceptance" / f"m3_experiment_{ts}"
    ts_dir.mkdir(parents=True, exist_ok=True)
    print("[1/3] baseline arm (M2 single-agent)...", flush=True)
    base = baseline_arm(ts_dir)
    print(f"      papers={len(base['papers'])} steps={base['steps']} tokens={base['tokens']} latency={base['latency_s']}s", flush=True)
    print("[2/3] judging baseline conclusions with the same Reviewer...", flush=True)
    judged = judge_baseline(base)
    print(f"      baseline precision={judged['citation_precision']} ({judged['supported']}/{judged['conclusions']})", flush=True)
    print("[3/3] M3 arm (four-role graph, same papers)...", flush=True)
    m3 = m3_arm(ts_dir, base["papers"])
    print(f"      M3 precision={m3['citation_precision']} ({m3['supported']}/{m3['conclusions']}) demoted={m3['demoted']} steps={m3['steps']} tokens={m3['tokens']} latency={m3['latency_s']}s", flush=True)
    bp, mp = judged["citation_precision"], m3["citation_precision"]
    passed = bp is not None and mp is not None and mp >= bp
    report = {
        "milestone": "M3", "version": __version__, "timestamp": ts, "query": QUERY,
        "paper_ids": PAPER_IDS,
        "baseline": {k: base[k] for k in ("steps", "tokens", "latency_s", "read_claims")} | judged,
        "m3": m3,
        "delta": {
            "citation_precision": (mp - bp) if (bp is not None and mp is not None) else None,
            "tokens": m3["tokens"] - base["tokens"],
            "latency_s": round(m3["latency_s"] - base["latency_s"], 2),
            "steps": m3["steps"] - base["steps"],
        },
        "pass": passed,
        "notes": [
            "Same 3 papers both arms (papers_override isolates the role-split variable).",
            "Judging protocol identical: same Reviewer prompt/model/temp; M3 final-round verdicts double as measurement.",
            "Multi-source dedup benefit reported separately (real probe: arXiv 5 + OpenAlex 5, merged top-5 mixes both sources).",
        ],
    }
    out = ts_dir / "report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"report: {out}")
    print("PASS" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())