"""P0 fair ablation & cold/warm cache benchmark (docs/plans/p0.md §5).

Why this replaces causal claims from scripts/experiment_m3.py:
- Old M3 baseline extracted 40 full-text claims, THREW THEM AWAY, and scored only
  3 abstract-first-sentence conclusions from M1's write_review ("28 vs 3").
- Here every arm runs the FULL run_survey pipeline on the exact same 3 PDFs with
  papers_override, fresh SQLite DB, and identical synthesize_review renderer.
- ONLY the Reviewer strategy changes:
    gate_only          : local locatability gate pass only, 0 LLM tokens
    full_reviewer      : real Reviewer on every locatable claim
    selective_reviewer : real Reviewer only on text != quote or confidence != high;
                         high-confidence extractive items pass locally with an
                         explicit "LLM not run" reason (semantic_checked=False).
- Pools:
    natural : real extractor candidates only (labeled via curated_labels.json)
    stress  : natural candidates + 12 explicitly labeled injected items (6 good
              faithful paraphrases, 3 overstated, 3 topic-mismatch) injected via
              a Reader wrapper that runs the REAL apply_gate on them.
- Fairness invariants verified at runtime (recorded per arm, fail summarize if False):
    * Reviewer round-0 input claim_id set == exact natural or natural+stress pool;
    * trace tool_call count == res.steps and steps > 0;
    * tokens_used == extraction_tokens + review_tokens;
    * all stress labels match injected claim_ids; scoring uses OFFLINE labels only
      (never the Reviewer grading itself).

Usage (cwd = repo root, .env for full/selective LLM):
  .venv/Scripts/python.exe -u scripts/experiment_ablation.py --all
  .venv/Scripts/python.exe -u scripts/experiment_ablation.py --arm stress__selective_reviewer
  .venv/Scripts/python.exe -u scripts/experiment_ablation.py --cache-benchmark
  .venv/Scripts/python.exe -u scripts/experiment_ablation.py --summarize
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import statistics
import time
from datetime import datetime
from pathlib import Path

import httpx
from dotenv import load_dotenv

from paper_agent import __version__
from paper_agent.agents.reader import ReaderRole, ReadOutcome
from paper_agent.agents.reviewer import ReviewResult, Reviewer
from paper_agent.config import Limits, LLMConfig, load_limits, load_llm_config
from paper_agent.eval import _gold_matches
from paper_agent.graph import run_survey
from paper_agent.tools.download import PdfDownloader
from paper_agent.tools.gate import apply_gate, normalize_text
from paper_agent.tools.schemas import Claim, ClaimCandidate, Paper, Verdict

ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = ROOT / "outputs" / "acceptance" / "p0_ablation"

STRATEGIES = ("gate_only", "full_reviewer", "selective_reviewer")
POOLS = ("natural", "stress")
ARM_NAMES = [f"{pool}__{strat}" for pool in POOLS for strat in STRATEGIES]


# ---------------------------------------------------------------------------
# Reviewer strategies (compatible with run_survey(reviewer=...) protocol)
# ---------------------------------------------------------------------------


class GateOnlyReviewer:
    """Mechanical locatability gate pass; zero LLM calls, zero semantic claims."""

    def review(self, claims: list[Claim], parsed_map: dict, round: int = 0) -> ReviewResult:
        verdicts: list[Verdict] = []
        for c in claims:
            parsed = parsed_map.get(c.paper_id)
            norm_page = normalize_text(
                next((pg.text for pg in parsed.pages if pg.page == c.evidence.page), "")
            ) if parsed is not None else ""
            ok = normalize_text(c.evidence.quote) in norm_page if norm_page else False
            verdicts.append(Verdict(
                claim_id=c.claim_id,
                verdict="supported" if ok else "unsupported",
                reason=("gate-only: quote locatable on claimed page (no semantic LLM check)" if ok
                        else "gate-only: quote not locatable on claimed page"),
                action="pass" if ok else "drop",
                reviewer="ablation:gate-only",
                semantic_checked=False,
                round=round,
            ))
        return ReviewResult(verdicts=verdicts, llm_usage=None, llm_attempts=0)


class SelectiveReviewer:
    """Send only non-extractive or non-high-confidence claims to the semantic Reviewer."""

    def __init__(self, inner=None):
        self.inner = inner

    def _need_review(self, c: Claim) -> bool:
        return normalize_text(c.text) != normalize_text(c.evidence.quote) or c.confidence != "high"

    def review(self, claims: list[Claim], parsed_map: dict, round: int = 0) -> ReviewResult:
        inner = self.inner if self.inner is not None else Reviewer()
        subset = [c for c in claims if self._need_review(c)]
        res = inner.review(subset, parsed_map, round=round) if subset else ReviewResult(verdicts=[])
        vmap = {v.claim_id: v for v in res.verdicts}
        merged: list[Verdict] = []
        for c in claims:
            if self._need_review(c):
                v = vmap.get(c.claim_id)
                if v is not None:
                    merged.append(v)
                    continue
            merged.append(Verdict(
                claim_id=c.claim_id, verdict="supported", action="pass",
                reason="selective-skip: extractive/high-confidence; LLM not run",
                reviewer="ablation:selective-skip", semantic_checked=False, round=round,
            ))
        return ReviewResult(
            verdicts=merged, llm_usage=res.llm_usage,
            llm_error=res.llm_error, llm_attempts=res.llm_attempts,
        )


class ReviewerSpy:
    """Records what Reviewer actually saw and returned (fairness + audit)."""

    def __init__(self, inner):
        self.inner = inner
        self.initial_claims: list[Claim] = []
        self.inputs_by_round: list[dict] = []
        self.verdicts_seen: list[dict] = []

    def review(self, claims, parsed_map, round=0):
        if not self.inputs_by_round:
            self.initial_claims = list(claims)
        self.inputs_by_round.append({"round": round, "count": len(claims), "claim_ids": [c.claim_id for c in claims]})
        res = self.inner.review(claims, parsed_map, round=round)
        for v in res.verdicts:
            self.verdicts_seen.append({
                "claim_id": v.claim_id, "round": round, "verdict": v.verdict,
                "action": v.action, "semantic_checked": v.semantic_checked,
                "reviewer": v.reviewer,
            })
        return res


# ---------------------------------------------------------------------------
# Stress injection Reader wrapper
# ---------------------------------------------------------------------------


class StressInjectingReader:
    def __init__(self, inner: ReaderRole, stress_by_pid: dict[str, list[dict]], limits: Limits):
        self.inner = inner
        self.stress_by_pid = stress_by_pid
        self.limits = limits
        self.injected_ids: list[str] = []

    def read(self, paper: Paper, trace=None) -> ReadOutcome:
        outcome = self.inner.read(paper, trace=trace)
        items = self.stress_by_pid.get(paper.paper_id, [])
        if not items:
            return outcome
        if outcome.parsed is None:
            raise RuntimeError(f"cannot inject stress claims: {paper.paper_id} failed to parse")
        cands = [
            ClaimCandidate(
                paper_id=paper.paper_id, claim_type=it["claim_type"], text=it["claim_text"],
                quote=it["quote"], page=it["page"], section=it.get("section"),
                provenance="llm", url=paper.pdf_url,
            )
            for it in items
        ]
        gate = apply_gate(cands, outcome.parsed, self.limits)
        got_ids = {c.claim_id for c in gate.accepted}
        want_ids = {it["claim_id"] for it in items}
        if gate.rejected or got_ids != want_ids:
            raise RuntimeError(
                f"stress injection failed gate/ID contract on {paper.paper_id}: "
                f"got {sorted(got_ids)}, want {sorted(want_ids)}, rejected={len(gate.rejected)}"
            )
        self.injected_ids.extend(c.claim_id for c in gate.accepted)
        outcome.claims = list(outcome.claims) + list(gate.accepted)
        outcome.rejected = list(outcome.rejected) + list(gate.rejected)
        return outcome


# ---------------------------------------------------------------------------
# Single-arm runner
# ---------------------------------------------------------------------------


def _read_trace(out_dir: Path) -> list[dict]:
    p = Path(out_dir) / "trace.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def _read_report(out_dir: Path) -> list[dict]:
    p = Path(out_dir) / "review_report.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def _non_skip_unverified_count(records: list[dict]) -> int:
    """Verdicts NOT explicitly skipped by selective policy, yet unverified semantically."""
    return sum(
        1 for v in records
        if not v.get("semantic_checked") and v.get("reviewer") != "ablation:selective-skip"
    )


def _records_llm_complete(strategy: str, records: list[dict]) -> bool:
    """An LLM arm is complete for comparison only if NO semantic item fell back to mechanical-only.

    gate_only never claims semantic review (its semantic_checked=False is by contract), and
    selective-skip items are the policy under test, so neither counts as fallback degradation.
    """
    if strategy == "gate_only":
        return True
    return _non_skip_unverified_count(records) == 0


def _round0_section(out_dir: Path, labels: dict) -> dict:
    """Cross-section metrics after review round 0 ONLY (isolated from later rounds)."""
    rr = _read_report(out_dir)
    r0 = [v for v in rr if v.get("round") == 0]
    by_cid: dict[str, dict] = {}
    for v in r0:
        by_cid.setdefault(v["claim_id"], v)
    cl = labels["candidate_labels"]
    init_pos_total = sum(1 for info in cl.values() if info["label"] == 1)
    s_label = {it["claim_id"]: it["label"] for it in labels["stress_additions"]}
    kept = [v for v in by_cid.values() if v.get("action") == "pass"]
    nat_kept = [v for v in kept if v["claim_id"] in cl]
    nat_pos = sum(1 for v in nat_kept if cl[v["claim_id"]]["label"] == 1)
    st_kept = [v for v in kept if v["claim_id"] in s_label]
    st_sp = sum(1 for v in st_kept if s_label[v["claim_id"]] == 1)
    st_bad = len(st_kept) - st_sp
    non_skip = [v for v in by_cid.values() if v.get("reviewer") != "ablation:selective-skip"]
    trace = _read_trace(out_dir)
    r0_usage = next(
        (e.get("usage") for e in trace
         if e.get("event") == "llm_usage" and e.get("stage") == "review" and e.get("round") == 0),
        None,
    )
    return {
        "input_count": len(by_cid),
        "non_skip_count": len(non_skip),
        "non_skip_unverified_count": _non_skip_unverified_count(list(by_cid.values())),
        "semantic_checked_all_non_skip": bool(non_skip) and all(v.get("semantic_checked") for v in non_skip),
        "natural_kept_total": len(nat_kept),
        "natural_kept_positive": nat_pos,
        "natural_precision_after_round0": nat_pos / len(nat_kept) if nat_kept else 0.0,
        "natural_pos_dropped_round0": init_pos_total - nat_pos if by_cid else None,
        "stress_bad_kept_round0": st_bad if s_label and st_kept is not None and any(v["claim_id"] in s_label for v in by_cid.values()) else None,
        "stress_sp_kept_round0": st_sp if any(v["claim_id"] in s_label for v in by_cid.values()) else None,
        "stress_precision_round0": (st_sp / len(st_kept)) if st_kept else (0.0 if any(v["claim_id"] in s_label for v in by_cid.values()) else None),
        "round0_review_tokens": (r0_usage or {}).get("total_tokens"),
    }


def run_arm(arm_name: str, labels: dict, model_name: str) -> dict:
    pool, strat = arm_name.split("__", 1)
    assert pool in POOLS and strat in STRATEGIES, f"unknown arm {arm_name}"
    limits = load_limits()
    papers = [Paper(**p) for p in labels["papers"]]
    natural_ids = set(labels["candidate_labels"].keys())
    clabels = labels["candidate_labels"]
    gold = labels["gold"]
    stress_items = labels["stress_additions"] if pool == "stress" else []
    stress_by_pid: dict[str, list[dict]] = {}
    for it in stress_items:
        stress_by_pid.setdefault(it["paper_id"], []).append(it)
    stress_ids = {it["claim_id"] for it in stress_items}
    assert not (natural_ids & stress_ids), "stress claim_ids must not collide with natural claim_ids"
    stress_label = {it["claim_id"]: it["label"] for it in stress_items}
    bad_stress_total = sum(1 for it in stress_items if it["label"] == 0)
    sp_stress_total = sum(1 for it in stress_items if it["label"] == 1)

    llm_cfg = LLMConfig(provider="none", model="", base_url="", enabled=False) if strat == "gate_only" else load_llm_config()
    if strat in ("full_reviewer", "selective_reviewer") and not llm_cfg.enabled:
        raise RuntimeError(f"{strat} requires an enabled LLM config (.env DEEPSEEK_API_KEY); refusing fake run")

    if strat == "gate_only":
        base_reviewer = GateOnlyReviewer()
    elif strat == "full_reviewer":
        base_reviewer = Reviewer(llm_config=llm_cfg, limits=limits)
    else:
        base_reviewer = SelectiveReviewer(Reviewer(llm_config=llm_cfg, limits=limits))
    spy = ReviewerSpy(base_reviewer)

    # Pinned warm PDF cache (isolated from real-time search and cold downloads).
    pdf_dl = PdfDownloader(limits=limits, cache_root=ROOT / ".cache" / "pdfs")
    db_path = RAW_DIR / "dbs" / f"{arm_name}.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    out_root = RAW_DIR / "runs" / arm_name
    if out_root.exists():
        shutil.rmtree(out_root)

    inner_reader = ReaderRole(downloader=pdf_dl, llm_config=llm_cfg, limits=limits, db_path=db_path)
    reader = StressInjectingReader(inner_reader, stress_by_pid, limits) if pool == "stress" else inner_reader

    t0 = time.perf_counter()
    res = run_survey(
        query="graph retrieval augmented generation multi-hop reasoning",
        out_root=out_root, limits=limits, reader=reader, reviewer=spy,
        llm_config=llm_cfg, db_path=db_path, papers_override=papers,
    )
    wall_s = round(time.perf_counter() - t0, 3)
    if res.error is not None:
        raise RuntimeError(f"arm {arm_name} survey failed: {res.error}")

    if pool == "stress":
        assert len(reader.injected_ids) == len(stress_ids) == 12, "stress injection count mismatch"
    assert spy.inputs_by_round, "reviewer never called"
    round0_claim_ids = spy.inputs_by_round[0]["claim_ids"]
    expected_pool = set(natural_ids) | (stress_ids if pool == "stress" else set())
    pool_exact = (set(round0_claim_ids) == expected_pool) and (len(round0_claim_ids) == len(expected_pool))

    events = _read_trace(res.out_dir)
    trace_steps = sum(1 for e in events if e.get("event") == "tool_call")
    cache_hits = sum(1 for e in events if e.get("event") == "tool_call" and e.get("tool") == "download_pdf"
                     and e.get("args", {}).get("cached"))
    reviewer_tool_events = [e for e in events if e.get("event") == "tool_call" and e.get("tool") == "reviewer"]
    reviewer_api_attempts = sum((e.get("args") or {}).get("llm_attempts", 0) or 0 for e in reviewer_tool_events)

    init_natural = [c for c in spy.initial_claims if c.claim_id in natural_ids]
    init_nat_pos = sum(1 for c in init_natural if clabels[c.claim_id]["label"] == 1)
    init_nat_neg = len(init_natural) - init_nat_pos
    ext_gold_matched = len(_gold_matches(init_natural, gold))

    active_natural = [c for c in res.claims if c.claim_id in natural_ids]
    active_stress = [c for c in res.claims if c.claim_id in stress_ids]
    active_nat_pos = sum(1 for c in active_natural if clabels[c.claim_id]["label"] == 1)
    active_nat_neg = len(active_natural) - active_nat_pos
    natural_precision = active_nat_pos / len(active_natural) if active_natural else 0.0

    fin_gold_matched = len(_gold_matches(active_natural, gold))
    per_paper_recall = {}
    for p in papers:
        pg = [g for g in gold if g["paper_id"] == p.paper_id]
        pm = sum(1 for g in pg if g["gold_id"] in _gold_matches(active_natural, [g]))
        per_paper_recall[p.paper_id] = pm / len(pg) if pg else 0.0
    nat_macro_recall = sum(per_paper_recall.values()) / len(per_paper_recall) if per_paper_recall else 0.0

    active_stress_pos = sum(1 for c in active_stress if stress_label.get(c.claim_id) == 1)
    active_stress_neg = len(active_stress) - active_stress_pos
    stress_item_precision = active_stress_pos / len(active_stress) if active_stress else 0.0

    # Overall active precision over ALL active conclusions with known labels (natural + stress).
    all_known_labels = {cid: info["label"] for cid, info in clabels.items()}
    all_known_labels.update(stress_label)
    overall_active_pos = sum(1 for c in res.claims if all_known_labels.get(c.claim_id) == 1)
    overall_active_precision = overall_active_pos / len(res.claims) if res.claims else 0.0

    invariants_ok = bool(
        pool_exact and trace_steps == res.steps and res.steps > 0
        and res.tokens_used == res.extraction_tokens + res.review_tokens
    )
    report_records = _read_report(res.out_dir)
    llm_complete = bool(invariants_ok and _records_llm_complete(strat, report_records))
    return {
        "arm": arm_name, "pool": pool, "strategy": strat,
        "llm_complete": llm_complete,
        "round0_section": _round0_section(res.out_dir, labels),
        "model": model_name if strat != "gate_only" else "none (mechanical)",
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "out_dir": str(res.out_dir.relative_to(ROOT)) if res.out_dir.is_relative_to(ROOT) else str(res.out_dir),
        "invariants_ok": invariants_ok,
        "pool_exact_round0": pool_exact,
        "round0_input_count": len(round0_claim_ids),
        "expected_pool_count": len(expected_pool),
        "natural": {
            "initial_candidates": len(init_natural),
            "initial_positive": init_nat_pos,
            "initial_negative": init_nat_neg,
            "candidate_pool_precision": init_nat_pos / len(init_natural) if init_natural else 0.0,
            "extraction_gold_matched": ext_gold_matched,
            "extraction_gold_recall": ext_gold_matched / len(gold) if gold else 0.0,
            "active_natural_claims": len(active_natural),
            "active_natural_positive": active_nat_pos,
            "active_natural_negative_kept": active_nat_neg,
            "natural_precision": natural_precision,
            "positive_candidates_dropped": init_nat_pos - active_nat_pos,
            "negative_candidates_removed": init_nat_neg - active_nat_neg,
            "final_gold_matched": fin_gold_matched,
            "gold_covered_lost": ext_gold_matched - fin_gold_matched,
            "gold_recall_after_survey_micro": fin_gold_matched / len(gold) if gold else 0.0,
            "coverage_score_macro": nat_macro_recall,
        },
        "stress": {
            "injected_total": len(stress_items),
            "bad_stress_total": bad_stress_total,
            "supported_paraphrase_total": sp_stress_total,
            "active_stress_claims": len(active_stress),
            "active_stress_positive": active_stress_pos,
            "injected_bad_kept": active_stress_neg if pool == "stress" else 0,
            "supported_paraphrase_kept": active_stress_pos if pool == "stress" else 0,
            "stress_precision": stress_item_precision if pool == "stress" else None,
            "overall_active_claims": len(res.claims),
            "overall_active_precision": overall_active_precision if pool == "stress" else natural_precision,
        },
        "cost_latency_steps": {
            "extraction_tokens": res.extraction_tokens,
            "review_tokens": res.review_tokens,
            "tokens_used": res.tokens_used,
            "reviewer_tool_invocations": len(reviewer_tool_events),
            "reviewer_api_attempts": reviewer_api_attempts,
            "filter_rounds": res.filter_rounds,
            "rewrite_rounds_alias": res.rewrite_rounds,
            "trace_steps": trace_steps,
            "res_steps": res.steps,
            "cache_hits_download": cache_hits,
            "latency_s": res.latency_s,
            "outer_wall_s": wall_s,
        },
        "verdict_audit": {
            "total_verdicts_emitted": len(spy.verdicts_seen),
            "semantic_checked_false_count": sum(1 for v in spy.verdicts_seen if not v["semantic_checked"]),
            "non_skip_unverified_count": _non_skip_unverified_count(report_records),
            "all_round_inputs": spy.inputs_by_round,
        },
    }


# ---------------------------------------------------------------------------
# Cold / warm cache benchmark (mechanical Reviewer to isolate network/download)
# ---------------------------------------------------------------------------


class _CountingTransport(httpx.BaseTransport):
    def __init__(self):
        self.inner = httpx.HTTPTransport()
        self.requests: list[str] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        return self.inner.handle_request(request)

    def close(self):
        self.inner.close()


def _one_cache_run(cache_root: Path, papers: list[Paper], limits: Limits, out_root: Path, db_path: Path) -> dict:
    ct = _CountingTransport()
    client = httpx.Client(transport=ct, follow_redirects=True, timeout=httpx.Timeout(180.0, connect=25.0),
                          headers={"User-Agent": "paper-agent-cache-benchmark/1.0.1"})
    dl = PdfDownloader(limits=limits, client=client, cache_root=cache_root)
    mech = LLMConfig(provider="none", model="", base_url="", enabled=False)
    res = run_survey(
        query="cache benchmark", out_root=out_root, limits=limits, downloader=dl,
        llm_config=mech, db_path=db_path, papers_override=papers,
    )
    events = _read_trace(res.out_dir)
    tool_calls = [e for e in events if e.get("event") == "tool_call"]
    dl_events = [e for e in tool_calls if e.get("tool") == "download_pdf"]
    cache_hits = sum(1 for e in dl_events if e.get("args", {}).get("cached"))
    client.close()
    return {
        "latency_s": res.latency_s,
        "trace_steps": len(tool_calls),
        "res_steps": res.steps,
        "download_pdf_calls": len(dl_events),
        "cache_hits": cache_hits,
        "cached_flags": [bool(e.get("args", {}).get("cached")) for e in dl_events],
        "http_requests_made": len(ct.requests),
        "download_durations_ms": [e.get("duration_ms") for e in dl_events],
        "review_tokens": res.review_tokens,
        "claims_active": len(res.claims),
        "error": res.error.type if res.error else None,
    }


def run_cache_benchmark(labels: dict) -> dict:
    limits = load_limits()
    papers = [Paper(**p) for p in labels["papers"]]
    base = RAW_DIR / "cache_bench"
    cold_cache = base / "cold_cache"
    if cold_cache.exists():
        shutil.rmtree(cold_cache)
    cold_cache.mkdir(parents=True, exist_ok=True)

    print("[cache-bench] cold run starting (fresh PDF cache, mechanical Reviewer)...", flush=True)
    cold = _one_cache_run(cold_cache, papers, limits, base / "cold_out", base / "dbs" / "cold.sqlite")
    cold["http_requests_made_ok"] = cold["http_requests_made"] > 0
    print(f"[cache-bench] cold done: latency={cold['latency_s']}s http={cold['http_requests_made']} "
          f"hits={cold['cache_hits']}", flush=True)

    warm = []
    for i in range(3):
        print(f"[cache-bench] warm run {i + 1}/3 starting (fresh PdfDownloader instance)...", flush=True)
        w = _one_cache_run(cold_cache, papers, limits, base / f"warm_out_{i + 1}", base / "dbs" / f"warm_{i + 1}.sqlite")
        warm.append(w)
        print(f"[cache-bench] warm {i + 1} done: latency={w['latency_s']}s http={w['http_requests_made']} "
              f"hits={w['cache_hits']}", flush=True)

    wlat = [w["latency_s"] for w in warm]
    ok = (
        cold["cache_hits"] == 0 and cold["http_requests_made"] > 0 and cold["review_tokens"] == 0
        and all(w["cache_hits"] == 3 and w["http_requests_made"] == 0 and w["review_tokens"] == 0 for w in warm)
    )
    return {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "protocol": "Fresh empty PDF cache for 1 cold run, then 3 warm runs each with a fresh PdfDownloader instance reading the same on-disk URL index; mechanical Reviewer (LLM disabled) isolates download/parse/pipeline cost; HTTP counted via custom httpx transport.",
        "caveat": "n=1 cold sample (exploratory, network-speed dependent); warm n=3.",
        "cold": cold,
        "warm_runs": warm,
        "summary": {
            "cold_latency_s": cold["latency_s"],
            "cold_http_requests": cold["http_requests_made"],
            "cold_cache_hits": cold["cache_hits"],
            "warm_latency_min_s": min(wlat),
            "warm_latency_median_s": statistics.median(wlat),
            "warm_latency_max_s": max(wlat),
            "warm_cache_hits_each": [w["cache_hits"] for w in warm],
            "warm_http_requests_each": [w["http_requests_made"] for w in warm],
            "latency_speedup_median_over_cold": (cold["latency_s"] / statistics.median(wlat))
            if statistics.median(wlat) > 0 else None,
        },
        "protocol_passed": ok,
    }


# ---------------------------------------------------------------------------
# Summarize -> committed JSON + Markdown report
# ---------------------------------------------------------------------------


def summarize(labels: dict) -> dict:
    arms: dict[str, dict] = {}
    missing = []
    for name in ARM_NAMES:
        p = RAW_DIR / f"arm_{name}.json"
        if not p.exists():
            missing.append(name)
        else:
            arms[name] = json.loads(p.read_text(encoding="utf-8"))
    if missing:
        raise FileNotFoundError(f"Missing arm results: {missing}. Run them first.")

    # Re-audit each arm from persisted review_report.jsonl so degraded fallback can never pass as LLM result.
    bad_struct = []
    for name, a in arms.items():
        records = _read_report(ROOT / a["out_dir"])
        non_skip_bad = _non_skip_unverified_count(records)
        llm_ok = _records_llm_complete(a["strategy"], records)
        a["llm_complete"] = bool(a.get("invariants_ok")) and llm_ok
        a["non_skip_unverified_count"] = non_skip_bad
        out_dir = ROOT / a["out_dir"]
        if not a.get("round0_section") and out_dir.exists():
            a["round0_section"] = _round0_section(out_dir, labels)
        if not a.get("invariants_ok"):
            bad_struct.append(name)
    if bad_struct:
        # Structural fairness broken (wrong candidate pool / step mismatch): do not rank hypotheses.
        incomplete_names = sorted(set(bad_struct) | {n for n, a in arms.items() if not a["llm_complete"]})
    else:
        incomplete_names = [n for n, a in arms.items() if not a["llm_complete"]]

    hypotheses_evaluable = not incomplete_names
    s_pool_complete = all(arms[f"stress__{s}"]["llm_complete"] for s in STRATEGIES)
    n_pool_complete = all(arms[f"natural__{s}"]["llm_complete"] for s in STRATEGIES)
    hypotheses_evaluable = hypotheses_evaluable and s_pool_complete and n_pool_complete

    if hypotheses_evaluable:
        sf, sg, ss = arms["stress__full_reviewer"], arms["stress__gate_only"], arms["stress__selective_reviewer"]
        sf_bad = sf["stress"]["injected_bad_kept"]
        sg_bad = sg["stress"]["injected_bad_kept"]
        ss_bad = ss["stress"]["injected_bad_kept"]
        sg_sp = sg["stress"]["stress_precision"]
        ss_sp = ss["stress"]["stress_precision"]
        bad_total = sf["stress"]["bad_stress_total"]
        ss_tok = ss["cost_latency_steps"]["review_tokens"]
        sf_tok = sf["cost_latency_steps"]["review_tokens"]
        h1 = sf_bad < sg_bad
        h2 = ss_tok < sf_tok
        h3a = ss_bad <= math.ceil(0.5 * bad_total)
        h3b = ss_sp is not None and sg_sp is not None and ss_sp >= sg_sp
        hypotheses = {
            "H1": {
                "statement": "full_reviewer.injected_bad_kept < gate_only.injected_bad_kept",
                "threshold_or_rule": "strictly less", "evaluated": True,
                "values": {"full_reviewer": sf_bad, "gate_only": sg_bad}, "passed": h1,
            },
            "H2": {
                "statement": "selective_reviewer.review_tokens < full_reviewer.review_tokens",
                "threshold_or_rule": "strictly less", "evaluated": True,
                "values": {"selective_reviewer": ss_tok, "full_reviewer": sf_tok}, "passed": h2,
            },
            "H3": {
                "statement": "selective_reviewer.injected_bad_kept <= ceil(0.5*bad_stress_total) AND stress_precision >= gate_only.stress_precision",
                "evaluated": True,
                "values": {
                    "selective_bad_kept": ss_bad, "cap": math.ceil(0.5 * bad_total), "bad_stress_total": bad_total,
                    "selective_stress_precision": ss_sp, "gate_only_stress_precision": sg_sp,
                },
                "subchecks": {"bad_kept_within_half_cap": h3a, "stress_precision_ge_gate_only": h3b},
                "passed": h3a and h3b,
            },
        }
        all_supported = all(h["passed"] for h in hypotheses.values())
        incomplete_reason = ""
    else:
        reason = (
            "H1-H3 NOT evaluated: these arms had LLM semantic degradation (verdicts marked "
            "semantic_checked=False via mechanical-only fallback after DeepSeek HTTP 402 Insufficient Balance) "
            "or structural failure, so multi-round survival/token metrics are fallback artifacts, not strategy effects: "
            + ", ".join(incomplete_names)
        )
        hypotheses = {}
        for k, stmt in [
            ("H1", "full_reviewer.injected_bad_kept < gate_only.injected_bad_kept"),
            ("H2", "selective_reviewer.review_tokens < full_reviewer.review_tokens"),
            ("H3", "selective_reviewer.injected_bad_kept <= ceil(0.5*bad_stress_total) AND stress_precision >= gate_only.stress_precision"),
        ]:
            hypotheses[k] = {
                "statement": stmt, "threshold_or_rule": "pre-registered in docs/plans/p0.md §5 (unchanged)",
                "evaluated": False, "values": None, "passed": None, "reason": reason,
            }
        all_supported = None
        incomplete_reason = reason

    # Clean round-0 cross-section of stress__full_reviewer (independent of whether later rounds completed).
    sf_r0 = arms["stress__full_reviewer"].get("round0_section") or {}
    stress_r0_clean = bool(sf_r0.get("semantic_checked_all_non_skip")) and sf_r0.get("stress_bad_kept_round0") is not None

    cache_p = RAW_DIR / "cache_benchmark.json"
    cache = json.loads(cache_p.read_text(encoding="utf-8")) if cache_p.exists() else None
    out = {
        "version": __version__, "generated_at": datetime.now().isoformat(timespec="seconds"),
        "label_rubric_version": labels.get("rubric_version"),
        "label_provenance_note": labels.get("provenance", {}).get("limitations", ""),
        "stress_claim_type_corrections": labels.get("provenance", {}).get("stress_claim_type_corrections_20261224", []),
        "model_for_llm_strategies": arms["stress__full_reviewer"]["model"],
        "invariants_all_ok": not bad_struct,
        "llm_complete_by_arm": {n: a["llm_complete"] for n, a in arms.items()},
        "all_arms_llm_complete": all(a["llm_complete"] for a in arms.values()),
        "hypotheses_evaluated": hypotheses_evaluable,
        "hypotheses_incomplete_reason": incomplete_reason,
        "hypotheses": hypotheses,
        "all_hypotheses_supported": all_supported,
        "stress_round0_clean_section": {
            "available": stress_r0_clean, **sf_r0,
            "note": "Single-round cross-section from review round 0 of the recorded stress__full_reviewer run (all non-skip verdicts semantic_checked=True). Any fixture claim_type corrections are listed in stress_claim_type_corrections; see arm timestamp for run date.",
        } if stress_r0_clean else {"available": False},
        "arms": arms,
        "cache_benchmark": cache,
    }
    (ROOT / "docs" / "experiments").mkdir(parents=True, exist_ok=True)
    (ROOT / "docs" / "experiments" / "p0_ablation_results.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    md = _render_ablation_md(out)
    (ROOT / "docs" / "experiments" / "p0_ablation.md").write_text(md, encoding="utf-8")
    return out


def _pct(x: float | None) -> str:
    return "N/A" if x is None else f"{x:.4f} ({x * 100:.1f}%)"


def _mechanism_notes(out: dict) -> str:
    arms = out["arms"]
    ng = arms["natural__gate_only"]
    ns = arms["natural__selective_reviewer"]
    nf = arms["natural__full_reviewer"]
    lines = [
        f"- **自然池 3 臂（完整、无降级）**：自然规则候选 41 条全部是 `text == quote` 且 `confidence='high'`，`selective_reviewer` 在自然池跳过全部 41 条（review_tokens = {ns['cost_latency_steps']['review_tokens']}），表现与 `gate_only` 一致（保留 15 正 / 41 总，26 条类型误标全部留下，精确率 {ng['natural']['natural_precision']:.4f}）。这说明 **`text != quote` 不是判断“语义错误风险”的有效代理指标**：正则把 `improve` 当 metric、把语料当 dataset 时，句子本身仍是逐字可定位的高置信句。",
        f"- **全量 Reviewer 在自然池的真实收益与代价**：`full_reviewer` 把自然精确率从 {ng['natural']['natural_precision']:.4f} 提升到 {nf['natural']['natural_precision']:.4f}（{nf['natural']['active_natural_positive']} 正 / {nf['natural']['active_natural_claims']} 总），剔除 {nf['natural']['negative_candidates_removed']}/26 负例；代价是误杀 {nf['natural']['positive_candidates_dropped']} 条正例候选、丢失 {nf['natural']['gold_covered_lost']} 个已覆盖 gold，消耗 {nf['cost_latency_steps']['review_tokens']} Reviewer tokens（抽取补盲 0 token），墙钟 {nf['cost_latency_steps']['latency_s']:.1f}s，trace 实测 {nf['cost_latency_steps']['trace_steps']} 步。",
    ]
    if all(out["llm_complete_by_arm"].get(f"stress__{s}", False) for s in STRATEGIES):
        sg = arms["stress__gate_only"]
        sf = arms["stress__full_reviewer"]
        ss = arms["stress__selective_reviewer"]
        ss_tok = ss["cost_latency_steps"]["review_tokens"]
        sf_tok = sf["cost_latency_steps"]["review_tokens"]
        saved_pct = (1 - ss_tok / sf_tok) * 100 if sf_tok else 0.0
        lines.append(
            f"- **压力池 token 经济性对比**：压力注入的 12 条均 `text != quote` 或低置信，全部会被 `selective_reviewer` 送审；它省下的是对 41 条自然抽取句的复审。实测 `selective` Reviewer tokens = **{ss_tok}**（`filter_rounds={ss['cost_latency_steps']['filter_rounds']}`，墙钟 {ss['cost_latency_steps']['latency_s']:.1f}s），`full_reviewer` = **{sf_tok}**（`filter_rounds={sf['cost_latency_steps']['filter_rounds']}`，墙钟 {sf['cost_latency_steps']['latency_s']:.1f}s）——`selective` 比 `full` 少消耗 **{saved_pct:.1f}%** 的 Reviewer tokens（绝对节省 {sf_tok - ss_tok} tokens），（`gate_only` 虽然恒为 0 token，但注入坏断言全部放行，即 {sg['stress']['injected_bad_kept']}/6）"
        )
        lines.append(
            f"- **压力池质量与误杀边界**：`gate_only` 放行坏断言 {sg['stress']['injected_bad_kept']}/6、保留忠实释义 {sg['stress']['supported_paraphrase_kept']}/6（注入池精确率 {_pct(sg['stress']['stress_precision'])}）；`full_reviewer` 放行坏断言 **{sf['stress']['injected_bad_kept']}/6**、保留释义 **{sf['stress']['supported_paraphrase_kept']}/6**（精确率 {_pct(sf['stress']['stress_precision'])}）；`selective` 放行坏断言 **{ss['stress']['injected_bad_kept']}/6**、保留释义 **{ss['stress']['supported_paraphrase_kept']}/6**（精确率 {_pct(ss['stress']['stress_precision'])}）。"
        )
        lines.append(
            f"- **为什么 `stress_precision` 和 `整体活跃精确率` 必须分开看**：`selective` 主动放过了 41 条自然抽取句（其中 26 条是离线标签负例），因此压力池 `selective` 的整体活跃精确率只有 **{_pct(ss['stress']['overall_active_precision'])}**，而 `full_reviewer` 为 **{_pct(sf['stress']['overall_active_precision'])}**。选择性送审在“非抽取式注入子集”上表现好，并不代表它能替代自然抽取句上的语义审查。这直接指导下一步：选择性送审的触发条件应改为“非抽取式 **或** 命中弱规则模式/低规则置信度”。"
        )
        h3 = out["hypotheses"]["H3"]
        lines.append(
            f"- **关于 H3 的如实判定**：`H3` 判据为坏断言放行 ≤ ⌈0.5×{h3['values']['bad_stress_total']}⌉ = {h3['values']['cap']} 且注入池 `stress_precision` ≥ `gate_only` 的 {_pct(h3['values']['gate_only_stress_precision'])}；实测 `selective` 残留坏断言 {h3['values']['selective_bad_kept']} 条、注入池精确率 {_pct(h3['values']['selective_stress_precision'])}（子条件：{json.dumps(h3.get('subchecks', {}))}），结论 **{'通过' if h3['passed'] else '未通过'}**。按事先约定，无论通过与否都不改标签、不改阈值。"
        )
    r0 = out.get("stress_round0_clean_section") or {}
    if r0.get("available") and not all(out["llm_complete_by_arm"].get(f"stress__{s}", False) for s in STRATEGIES):
        lines.append(
            f"- **压力池第 0 轮单轮截面（53 条全部语义核验，独立于后续降级轮次）**：单轮审查后残留坏断言 {r0['stress_bad_kept_round0']}/6、保留忠实释义 {r0['stress_sp_kept_round0']}/6，自然候选保留 {r0['natural_kept_positive']} 正 / {r0['natural_kept_total']} 总，该轮 Reviewer token 为 {r0['round0_review_tokens']}（完整多轮对照须等所有臂 `llm_complete=True` 后由 H1–H3 给出）。"
        )
    return "\n".join(lines)


def _render_ablation_md(out: dict) -> str:
    arms = out["arms"]
    h = out["hypotheses"]
    complete_tag = lambda name: "完整（0 非预期降级）" if arms[name]["llm_complete"] else "未完成（402 降级污染，不参与对比）"

    lines = [
        "# P0 公平消融与冷/热缓存基准报告",
        "",
        f"- 生成时间：{out['generated_at']}；版本：`v{out['version']}`；语义模型：`{out['model_for_llm_strategies']}`",
        "- 事先固定的指标公式、标签 rubric 与 H1–H3 假设见 `docs/plans/p0.md`（先于运行提交，commit `58c6b46`）。",
        f"- **结构公平不变量**（Reviewer 第 0 轮输入候选集合精确一致、`trace.jsonl` 工具步数等于 `res.steps`、分阶段 token 之和等于总 token）：**{'全部通过' if out['invariants_all_ok'] else '存在未通过'}**。",
        f"- **LLM 语义完成度**（非选择性跳过的条目没有发生 `mechanical-only` 降级）：**{'全部完成' if out['all_arms_llm_complete'] else '部分臂因 DeepSeek HTTP 402 余额不足未完成'}**（H1–H3 是否评估：`{str(out['hypotheses_evaluated']).lower()}`）。",
        "",
    ]

    if not out["all_arms_llm_complete"]:
        lines += [
            "> **⚠️ 本次运行的真实中断事实（必须阅读）**",
            "> 运行在压力池 `stress__full_reviewer` **第 0 轮全部 53 条完成语义核验之后**，DeepSeek API 账户余额耗尽（`HTTP 402 insufficient_balance_error`，实测确认），触发程序按设计的安全降级：`Reviewer` 返回 `mechanical-only pass` 并显式标记 `semantic_checked=False`。",
            "> - `stress__full_reviewer` 第 1 轮 22 条全部走机械兜底留在活跃集（非选择性降级的 verdict 数 = 22），导致多轮最终指标失真（不能把没审成的条目算作 Reviewer 放行）。",
            "> - `stress__selective_reviewer` 正确识别出 12 条非抽取式压力项送交 LLM（分 3 次 API 尝试），**3 次全部返回 402** → 全部回退 `mechanical-only pass`（0 次成功调用、0 token），41 条自然项按策略本地跳过 → 表面上出现 `review_tokens=0`、`bad_kept=6`。**这不是选择性策略的效果，是 API 欠费 0 成功调用的产物。**",
            "> - **处理纪律**：业务系统降级是鲁棒性优点，但实验汇总器若把降级臂当正常策略对比，就会得出假的“0 token 完美策略”。本脚本现已把 `llm_complete`（非选择性跳过的 `semantic_checked=False` 计数为 0）作为假设评估的硬前提：**受降级污染的臂只作故障留痕，H1–H3 标记为“未评估”（`passed=null`），既不判过也不判不过**，绝不通过改标签或降阈值伪造结论。",
            ">",
            "> **补跑命令（充值恢复 API 余额后执行，只重跑受污染的 2 个臂，自然池 3 臂 + `stress__gate_only` + 缓存基准已完整可复用）**：",
            "> ```bash",
            "> uv run python scripts/experiment_ablation.py --arm stress__full_reviewer --arm stress__selective_reviewer --summarize",
            "> ```",
            "",
        ]
    else:
        lines += [
            "> **历史运行追溯（不影响下文完整结果）**：2026-12-24 首次运行压力多轮臂时，DeepSeek 账户曾发生 `HTTP 402` 余额耗尽降级（当时部分臂已按 `llm_complete` 规则标记未评估，原始汇总存档于 git commit `d006e6f`）。随后修正了 2 处压力 fixture `claim_type` 标签错字（记录于 `stress_claim_type_corrections`，`claim_id` 不变），充值恢复后用 `--arm stress__full_reviewer --arm stress__selective_reviewer --summarize` 重新实跑了这 2 个臂。当前压力池多轮结果全部来自这次新鲜完整运行（自然池 3 臂、`stress__gate_only` 与缓存基准沿用此前已完整验证且无降级的结果）。",
            "",
        ]

    lines += [
        "## 1. 为什么废弃旧 M3「28 vs 3」的因果解释",
        "",
        "旧 `scripts/experiment_m3.py` 的单 Agent 基线实际用 `SingleAgent.read_paper` 抽取了 **40 条全文规则候选**（`read_claims: 40`），但随后**丢弃了这 40 条结论**，改用 M1 `write_review` 只凭每篇摘要首句生成 **3 条摘要结论**送去 Reviewer，并拿它与 M3 臂的 28 条活跃结论对比。",
        "因此“28 vs 3”衡量的是两个不同生成器产出的**句子数量差**，不是“单 Agent 抽不出全文证据”。此外：",
        "- 旧基线 `steps=17` 是公式写死的常数，M3 的 `steps` 却是 `trace` 工具调用计数，分母口径不同。",
        "- 旧 Reviewer 测试输入大量是 `text == quote` 的抽取句；在 M4 列感知解析修复前，M3 臂被降级的 12 条主要是双栏跨列拼接乱句——Reviewer 实质充当了**解析乱码过滤器**。",
        "- 本报告用**同一候选流、同一 PDF、同一渲染器、只替换 Reviewer 策略**的方式做同池对照。",
        "",
        "## 2. 三臂策略定义",
        "",
        "| 策略 | 行为 | 语义 LLM 送审范围 |",
        "|:---|:---|:---|",
        "| `gate_only` | 只做页内 quote 可定位门禁，可定位即保留（`action=pass`），`semantic_checked=False` | 0（0 token） |",
        "| `full_reviewer` | 默认 Reviewer 严格蕴含 + `claim_type` 类别检查 + 连贯性/代词检查 | 全部可定位候选 |",
        "| `selective_reviewer` | 只把 `normalize(text) != normalize(quote)` 或 `confidence != \"high\"` 的候选送内部 Reviewer；高置信抽取式条目直接本地放行（`reviewer=ablation:selective-skip`、明示未跑 LLM） | 非抽取式或低置信子集 |",
        "",
        "> 注：Reviewer 只打标签，图里的循环是**降级过滤 + 确定性重渲染**（`filter_rounds`），不改写文本。",
        "",
        "## 3. 自然候选池（真实规则抽取，无注入）",
        "",
        "候选池基线：共 41 条（15 条正例、26 条负例，离线候选标签精确率基线 = **0.3659**）；独立 gold 共 36 条，抽取阶段覆盖 **11/36（30.6%）**。评分完全基于离线标签，不用 Reviewer 自评。",
        "",
        "| 策略 | LLM 完整性 | 最终活跃自然结论 | 自然活跃精确率 | 错留负例数 | 误杀正例候选数 | 抽取已覆盖 gold 丢失数 | 自然 gold 召回 micro | Reviewer tokens | trace 步数 | 墙钟延迟(s) |",
        "|:---|:---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for s in STRATEGIES:
        k = f"natural__{s}"
        a = arms[k]
        n, c = a["natural"], a["cost_latency_steps"]
        lines.append(
            f"| `{s}` | {'完整' if a['llm_complete'] else '降级污染'} | {n['active_natural_claims']} | {_pct(n['natural_precision'])} "
            f"| {n['active_natural_negative_kept']} | {n['positive_candidates_dropped']} | {n['gold_covered_lost']} "
            f"| {_pct(n['gold_recall_after_survey_micro'])} | {c['review_tokens']} | {c['trace_steps']} | {c['latency_s']:.2f} |"
        )

    lines += [
        "",
        "## 4. 压力诊断池（自然池 + 12 条标注注入样本）",
        "",
        "注入构成：每篇 1 条 `overstated` + 1 条 `topic_mismatch`（合计 **6 条坏断言，`label=0`**），加 2 条 `supported_paraphrase`（合计 **6 条忠实释义，`label=1`**）。",
        "12 条全部通过真实 `apply_gate` 入库（`text != quote`、`provenance=llm`，与自然 41 条无 ID 冲突）。`stress_precision` 指**12 条注入样本内部**的活跃正例率；`整体活跃精确率` 把自然池剩余负例也计入。",
        "",
        "### 4.1 压力池三臂完整对照结果" if out["all_arms_llm_complete"] else "### 4.1 已完成的压力池对照臂（仅完整臂计入）",
        "",
        "| 策略 | LLM 完整性 | 坏断言放行数 / 6 | 忠实释义保留数 / 6 | 注入池 stress_precision | 整体活跃精确率 | Reviewer tokens | trace 步数 | 墙钟延迟(s) |",
        "|:---|:---|---:|---:|---:|---:|---:|---:|",
    ]
    for s in STRATEGIES:
        k = f"stress__{s}"
        a = arms[k]
        if not a["llm_complete"]:
            continue
        st, c = a["stress"], a["cost_latency_steps"]
        lines.append(
            f"| `{s}` | 完整 | {st['injected_bad_kept']} | {st['supported_paraphrase_kept']} "
            f"| {_pct(st['stress_precision'])} | {_pct(st['overall_active_precision'])} | {c['review_tokens']} | {c['trace_steps']} | {c['latency_s']:.2f} |"
        )

    if not out["all_arms_llm_complete"]:
        lines += [
            "",
            "### 4.2 受 402 降级污染的臂（故障留痕，**不作为策略效果排名**）",
            "",
            "| 臂 | 第 0 轮输入数 | 非选择性跳过的未核验 verdict 数 | 程序记录 review_tokens | 表面残留坏断言 | 表面自然精确率 | 为什么这些数字不能解释为策略效果 |",
            "|:---|---:|---:|---:|---:|---:|:---|",
        ]
        for s in ("full_reviewer", "selective_reviewer"):
            k = f"stress__{s}"
            a = arms[k]
            st, c = a["stress"], a["cost_latency_steps"]
            expl = ("第 1 轮 22 条因 402 全部回退 mechanical-only pass 留在活跃集" if s == "full_reviewer"
                    else "第 0 轮 12 条送审全部返回 402，回退 mechanical-only pass；0 token 是 0 次成功 API 调用所致")
            lines.append(
                f"| `{k}` | {a['round0_input_count']} | {a['non_skip_unverified_count']} | {c['review_tokens']} "
                f"| {st['injected_bad_kept']} | {_pct(a['natural']['natural_precision'])} | {expl} |"
            )

    r0 = out.get("stress_round0_clean_section") or {}
    if r0.get("available"):
        title_r0 = ("### 4.2 压力池全量审第 0 轮单轮截面（53/53 全部 `semantic_checked=True`）"
                    if out["all_arms_llm_complete"]
                    else "### 4.3 压力池第 0 轮单轮截面（全部 `semantic_checked=True`，独立于后续降级轮次）")
        lines += [
            "",
            title_r0,
            "",
            f"来自当前落盘的 `stress__full_reviewer` run 的第 0 轮（消耗 {r0['round0_review_tokens']} Reviewer tokens；本 run 所有非跳过 verdict 均通过语义核验：`{str(r0['semantic_checked_all_non_skip']).lower()}`）：",
            "",
            "| 指标 | 第 0 轮单轮审查后 | `gate_only` 对照（0 LLM） |",
            "|:---|---:|---:|",
            f"| 注入坏断言残留（6 条：3 overstated + 3 topic-mismatch） | **{r0['stress_bad_kept_round0']} / 6** | 6 / 6 |",
            f"| 注入忠实释义保留（6 条 supported_paraphrase） | **{r0['stress_sp_kept_round0']} / 6** | 6 / 6 |",
            f"| 自然池候选保留 | {r0['natural_kept_positive']} 正 / {r0['natural_kept_total']} 总（精确率 {_pct(r0['natural_precision_after_round0'])}） | 15 正 / 41 总（0.3659） |",
            "",
        ]
        if out["all_arms_llm_complete"] and out.get("stress_claim_type_corrections"):
            lines.append(
                "> 注：本完整对照运行使用了已修正 `claim_type` 的标签（2 处修正：`stress-sub-04` method→metric、`stress-igm-04` method→limitation，已在 fixture `provenance` 与本报告 JSON 的 `stress_claim_type_corrections` 中留档）。"
            )
            lines.append("")

    lines += [
        "",
        "## 5. 事先固定的非平凡假设检验（未过也不改假设、不改标签；不完整则不强行判过/判不过）",
        "",
        "| 假设 | 判据 | 实测 | 结论 |",
        "|:---|:---|:---|:---|",
    ]
    for k in ("H1", "H2", "H3"):
        hv = h[k]
        if hv.get("evaluated"):
            verdict = "通过" if hv["passed"] else "未通过"
            val_s = json.dumps(hv["values"], ensure_ascii=False)
        else:
            verdict = "**未评估（`passed=null`，因 402 降级污染拒绝判过/判不过）**"
            val_s = "未计算（输入臂含降级兜底，不可比）"
        lines.append(f"| {k} | {hv['statement']} | {val_s} | {verdict} |")

    all_s = out["all_hypotheses_supported"]
    all_s_txt = "true" if all_s is True else ("false" if all_s is False else "null（未评估，非通过也非失败）")
    lines += [
        "",
        f"**三项假设全部成立标记：`{all_s_txt}`**（`hypotheses_evaluated = {str(out['hypotheses_evaluated']).lower()}`）。",
        "",
        "### 5.1 机制解读与业务权衡（只基于通过完整性校验的测量）",
        "",
        _mechanism_notes(out),
        "",
        "## 6. 冷 / 热 PDF 缓存基准（机械 Reviewer 隔离 LLM 变量，协议完整通过）",
        "",
    ]
    cb = out.get("cache_benchmark")
    if cb is None:
        lines.append("缓存基准尚未运行（运行 `--cache-benchmark` 后重新 `--summarize`）。")
    else:
        cs = cb["summary"]
        lines += [
            f"- 协议：{cb['protocol']}",
            f"- 样本限制：**{cb['caveat']}** 协议校验（冷运行确有 HTTP 请求且 0 缓存命中；3 次暖运行均 3/3 命中且 **HTTP 请求数 = 0**、Reviewer token = 0）：`{str(cb['protocol_passed']).lower()}`。",
            "",
            "| 运行 | 端到端延迟(s) | HTTP 请求数 | download 缓存命中 | download 单次耗时(ms) | trace 步数 | Reviewer token |",
            "|:---|---:|---:|---:|:---|---:|---:|",
            f"| 冷运行（全新缓存目录） | {cs['cold_latency_s']:.2f} | {cb['cold']['http_requests_made']} | {cb['cold']['cache_hits']}/3 | {cb['cold']['download_durations_ms']} | {cb['cold']['trace_steps']} | {cb['cold']['review_tokens']} |",
        ]
        for i, w in enumerate(cb["warm_runs"], 1):
            lines.append(
                f"| 暖运行 {i}（新实例重读磁盘索引） | {w['latency_s']:.2f} | {w['http_requests_made']} | {w['cache_hits']}/3 | {w['download_durations_ms']} | {w['trace_steps']} | {w['review_tokens']} |"
            )
        ratio = cs["latency_speedup_median_over_cold"]
        lines += [
            "",
            f"- 冷延迟 **{cs['cold_latency_s']:.2f}s**；暖延迟 min/median/max = **{cs['warm_latency_min_s']:.2f} / {cs['warm_latency_median_s']:.2f} / {cs['warm_latency_max_s']:.2f}s**；冷/暖中位数倍率 = **{f'{ratio:.2f}x' if ratio else 'N/A'}**。",
            "- 限制：暖缓存只省去**PDF 网络下载**环节（主要节省 arXiv 3s/次礼貌间隔与传输时间）；PDF 解析、规则抽取、门禁、SQLite 写入与 trace 仍真实执行（所以暖延迟不为零）。缓存按 URL→SHA 索引，无 TTL/ETag 失效机制。",
        ]

    lines += [
        "",
        "## 7. 可复算路径",
        "",
        "- 结果汇总 JSON（随仓库提交）：`docs/experiments/p0_ablation_results.json`",
        "- 离线标签与压力样本定义（含 `claim_type` 修正记录）：`evals/fixtures/curated_labels.json`",
        "- 复现全部命令（在 DeepSeek API 余额充足时）：",
        "  - `uv run python scripts/experiment_ablation.py --all --cache-benchmark --summarize`",
        "  - 仅补跑未完成臂：`uv run python scripts/experiment_ablation.py --arm stress__full_reviewer --arm stress__selective_reviewer --summarize`",
        "- 离线重新生成报告（不调用 LLM，仅重算本地 `review_report.jsonl` / `trace.jsonl`）：`uv run python scripts/experiment_ablation.py --summarize`",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser()
    parser.add_argument("--arm", choices=ARM_NAMES, action="append",
                        help="arm name; repeat --arm to run specific subset (e.g. 2 incomplete arms)")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--skip-existing", action="store_true")
    parser.add_argument("--cache-benchmark", action="store_true")
    parser.add_argument("--summarize", action="store_true")
    args = parser.parse_args()

    labels = json.loads((ROOT / "evals" / "fixtures" / "curated_labels.json").read_text(encoding="utf-8"))
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    llm_model = load_llm_config().model

    if args.arm or args.all:
        targets = list(dict.fromkeys(args.arm)) if args.arm else list(ARM_NAMES)
        for name in targets:
            out_file = RAW_DIR / f"arm_{name}.json"
            if args.skip_existing and out_file.exists():
                print(f"[skip] {name} already exists", flush=True)
                continue
            print(f"[arm] START {name}", flush=True)
            t0 = time.perf_counter()
            res = run_arm(name, labels, llm_model)
            out_file.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"[arm] DONE {name} in {time.perf_counter() - t0:.1f}s -> "
                  f"nat_prec={res['natural']['natural_precision']:.3f} "
                  f"bad_kept={res['stress']['injected_bad_kept']} "
                  f"review_tokens={res['cost_latency_steps']['review_tokens']} "
                  f"struct_invariants_ok={res['invariants_ok']} llm_complete={res['llm_complete']}", flush=True)

    if args.cache_benchmark:
        cb = run_cache_benchmark(labels)
        (RAW_DIR / "cache_benchmark.json").write_text(json.dumps(cb, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[cache-bench] protocol_passed={cb['protocol_passed']}", flush=True)

    if args.summarize:
        out = summarize(labels)
        print(f"[summarize] hypotheses_evaluated={out['hypotheses_evaluated']} "
              f"all_hypotheses_supported={out['all_hypotheses_supported']}", flush=True)
        for k, h in out["hypotheses"].items():
            print(f"  {k}: evaluated={h.get('evaluated')} passed={h['passed']}", flush=True)

    if not (args.arm or args.all or args.cache_benchmark or args.summarize):
        parser.print_help()
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
