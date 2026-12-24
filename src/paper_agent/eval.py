"""P0 evaluation engine: five case categories, honest metrics, failure clustering.

Why this differs from v1.0.0 (manual §8.3.1 rules fixed in docs/plans/p0.md first):
- Never uses ``text == quote`` self-entailment to claim semantic accuracy.
- Extraction cases actually call ``extract_claims`` + ``apply_gate`` on pinned
  PDFs and score against an offline curated label set (candidate precision and
  independent gold containment recall on the same page & claim_type).
- Reviewer cases are independent paraphrases (``claim_text != quote``) with
  supported / overstated / topic-mismatch labels. TPR/FPR are reported separately
  and only counted as semantic when every relevant verdict has
  ``semantic_checked=True``. Key-free CI checks the mechanical fallback contract
  instead and reports semantic TPR/FPR as null (never fabricated).
- Top-level ``avg_cost``, ``avg_latency`` and ``avg_steps`` come ONLY from real
  end-to-end ``run_survey`` executions (pipeline tokens, pipeline wall clock, and
  actual ``tool_call`` records in trace.jsonl) — never averaged with zero-token
  local checks or hardcoded step constants.
- Final end-to-end citation quality is scored against the offline curated labels,
  not re-judged by the same Reviewer that filtered the survey (no self-grading).
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

import httpx

from . import __version__
from .agents.reviewer import Reviewer
from .config import Limits, LLMConfig, load_limits
from .tools.compare import compare_papers
from .tools.download import PdfDownloader
from .tools.extract import extract_claims
from .tools.gate import apply_gate, normalize_text
from .tools.parse import ParseResult, parse_pdf
from .tools.schemas import Claim, ClaimEvidence, Paper, SearchResult

CATEGORIES = (
    "topic_search",
    "single_paper_read",
    "multi_paper_compare",
    "failure_handling",
    "security_boundary",
)
REQUIRED_METRICS = (
    "paper_precision@k",
    "paper_recall@k",
    "extraction_precision",
    "extraction_recall",
    "citation_precision",
    "coverage_score",
    "hallucination_rate",
    "avg_cost",
    "avg_latency",
    "avg_steps",
)
# Pre-registered in docs/plans/p0.md §4 before running the semantic model.
REVIEWER_TPR_MIN = 0.75
REVIEWER_FPR_MAX = 0.25


@dataclass
class CaseResult:
    case_id: str
    category: str
    passed: bool
    failure_type: str | None = None
    reason: str = ""
    metrics: dict = field(default_factory=dict)
    tokens: int = 0
    latency_s: float = 0.0
    steps: int = 0
    paper_id: str | None = None
    claim_type: str | None = None


@dataclass
class EvalContext:
    root: Path
    limits: Limits = field(default_factory=load_limits)
    llm_config: LLMConfig | None = None
    search_fn: Callable[[str], SearchResult] | None = None
    downloader_factory: Callable[[], PdfDownloader] | None = None
    llm_client: object = None
    survey_fn: Callable | None = None
    label_path: Path | None = None
    _parsed: dict = field(default_factory=dict)
    _dl: PdfDownloader | None = None
    _extract_cache: dict = field(default_factory=dict)
    _labels_cache: dict | None = None

    def make_downloader(self) -> PdfDownloader:
        if self.downloader_factory is not None:
            return self.downloader_factory()
        if self._dl is None:
            self._dl = PdfDownloader(limits=self.limits, cache_root=self.root / ".cache" / "pdfs")
        return self._dl

    def parsed_for(self, sha: str, pdf_url: str) -> ParseResult:
        if sha in self._parsed:
            return self._parsed[sha]
        from .tools.schemas import ToolError

        pdf_path = self.root / ".cache" / "pdfs" / f"{sha}.pdf"
        if not pdf_path.exists():
            dl = self.make_downloader().download(pdf_url)
            if dl.error is not None:
                return ParseResult(path=pdf_url, sha256=sha, error=dl.error)
            pdf_path = Path(dl.path)
        real_sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        if real_sha != sha:
            parsed = ParseResult(
                path=str(pdf_path), sha256=real_sha,
                error=ToolError(type="pdf_sha_mismatch",
                                message=f"expected pdf sha256 {sha}, got {real_sha}"),
            )
            self._parsed[sha] = parsed
            return parsed
        parsed = parse_pdf(pdf_path, sha256=sha)
        self._parsed[sha] = parsed
        return parsed

    def labels(self) -> dict:
        if self._labels_cache is None:
            p = self.label_path or (self.root / "evals" / "fixtures" / "curated_labels.json")
            self._labels_cache = json.loads(p.read_text(encoding="utf-8"))
        return self._labels_cache

    def searcher(self, query: str) -> SearchResult:
        if self.search_fn is not None:
            return self.search_fn(query)
        from .tools.search_multi import MultiSourceSearcher

        return MultiSourceSearcher(limits=self.limits).search(query, max_results=self.limits.search_top_k)

    def search_for_case(self, case: dict) -> SearchResult:
        fx = case.get("fixture")
        if fx:
            data = json.loads((self.root / "evals" / "fixtures" / fx).read_text(encoding="utf-8"))
            data.pop("_provenance", None)
            return SearchResult(**data)
        return self.searcher(case["query"])


def _gold_matches(claims: list[Claim], gold_items: list[dict]) -> set[str]:
    """Pre-registered matching rule (p0.md §2.2): same paper (implicit via caller/page),
    same page, same claim_type, and gold quote verbatim-contained in candidate quote."""
    matched: set[str] = set()
    for c in claims:
        cq = normalize_text(c.evidence.quote)
        for g in gold_items:
            gid = g["gold_id"]
            if gid in matched or g["paper_id"] != c.paper_id:
                continue
            if g["claim_type"] == c.claim_type and g["page"] == c.evidence.page:
                if normalize_text(g["quote"]) in cq:
                    matched.add(gid)
    return matched


def _check_extraction_quality(case: dict, ctx: EvalContext) -> CaseResult:
    cid, cat = case["case_id"], case["category"]
    pid, sha = case["paper_id"], case["pdf_sha256"]
    labels = ctx.labels()
    prov_sha = (labels.get("provenance", {}).get("pdf_sha256") or {}).get(pid)
    if prov_sha and prov_sha != sha:
        return CaseResult(cid, cat, False, "label_pdf_mismatch",
                          f"case sha {sha} != label provenance sha {prov_sha}", paper_id=pid)
    parsed = ctx.parsed_for(sha, case["pdf_url"])
    if parsed.error is not None:
        return CaseResult(cid, cat, False, parsed.error.type, parsed.error.message,
                          paper_id=pid, steps=1)
    llm_cfg = ctx.llm_config
    enabled = bool(llm_cfg and llm_cfg.enabled)
    cache_key = (pid, sha, enabled)
    if cache_key not in ctx._extract_cache:
        t0 = time.perf_counter()
        ext = extract_claims(parsed, pid, case.get("abs_url") or f"https://arxiv.org/abs/{pid.split(':')[1]}",
                             ctx.limits, llm_cfg, llm_client=ctx.llm_client)
        gate = apply_gate(ext.candidates, parsed, ctx.limits)
        ctx._extract_cache[cache_key] = (ext, gate, time.perf_counter() - t0)
    ext, gate, comp_latency = ctx._extract_cache[cache_key]

    clabels = labels.get("candidate_labels", {})
    accepted = gate.accepted
    unlabeled = [c.claim_id for c in accepted if c.claim_id not in clabels]
    tp = sum(1 for c in accepted if c.claim_id in clabels and clabels[c.claim_id]["label"] == 1)
    precision = tp / len(accepted) if accepted else 0.0

    gold_items = [g for g in labels.get("gold", []) if g["paper_id"] == pid]
    matched = _gold_matches(accepted, gold_items)
    recall = len(matched) / len(gold_items) if gold_items else 0.0

    llm_tokens = (ext.llm_usage or {}).get("total_tokens", 0) or 0
    # Component steps = two real local tool stages (extract_claims + apply_gate) + real LLM calls.
    comp_steps = 2 + ext.llm_calls
    err = ext.llm_error
    passed = (not unlabeled) and (err is None or not enabled) and gold_items and len(accepted) > 0
    ft = None if passed else ("unlabeled_candidates" if unlabeled else "extraction_llm_error")
    reason = "" if passed else f"unlabeled={len(unlabeled)}, llm_error={err.type if err else None}"
    return CaseResult(
        cid, cat, bool(passed), ft, reason,
        metrics={
            "kind": "extraction_quality", "paper_id": pid,
            "extraction_precision": precision, "extraction_recall": recall,
            "extracted": len(accepted), "true_positives": tp,
            "gold_total": len(gold_items), "gold_matched": len(matched),
            "matched_gold_ids": sorted(matched), "unlabeled_candidates": len(unlabeled),
            "unlabeled_ids": unlabeled[:20], "gate_rejected": len(gate.rejected),
            "llm_enabled": enabled, "llm_calls": ext.llm_calls,
            "component_latency_s": round(comp_latency, 4),
        },
        tokens=llm_tokens, steps=comp_steps, paper_id=pid,
    )


def _check_reviewer_pairs(case: dict, ctx: EvalContext) -> CaseResult:
    cid, cat = case["case_id"], case["category"]
    pairs = case["pairs"]
    pid = case["paper_id"]
    non_independent = [p["claim_id"] for p in pairs if normalize_text(p["claim_text"]) == normalize_text(p["quote"])]
    if non_independent:
        return CaseResult(cid, cat, False, "tautological_pair",
                          f"{len(non_independent)} pairs have text == quote: {non_independent}",
                          metrics={"kind": "reviewer_pairs"}, paper_id=pid)
    parsed = ctx.parsed_for(case["pdf_sha256"], case["pdf_url"])
    if parsed.error is not None:
        return CaseResult(cid, cat, False, parsed.error.type, parsed.error.message,
                          metrics={"kind": "reviewer_pairs"}, paper_id=pid, steps=1)
    claims = [
        Claim(
            claim_id=p["claim_id"], paper_id=pid, claim_type=p["claim_type"], text=p["claim_text"],
            evidence=ClaimEvidence(url=case.get("abs_url") or f"https://arxiv.org/abs/{pid.split(':')[1]}",
                                   page=p["page"], section=p.get("section"), quote=p["quote"]),
            confidence="medium", extracted_by="eval-paraphrase",
        )
        for p in pairs
    ]
    reviewer = Reviewer(llm_config=ctx.llm_config, llm_client=ctx.llm_client, limits=ctx.limits)
    res = reviewer.review(claims, {pid: parsed}, round=0)
    vmap = {v.claim_id: v for v in res.verdicts}
    tp = fn = fp = tn = sem_n = 0
    details = []
    for p, c in zip(pairs, claims):
        v = vmap.get(p["claim_id"])
        pred_supported = bool(v is not None and v.verdict == "supported" and v.action == "pass")
        gold_supported = p["gold_label"] == "supported"
        if gold_supported and pred_supported:
            tp += 1
        elif gold_supported and not pred_supported:
            fn += 1
        elif not gold_supported and pred_supported:
            fp += 1
        else:
            tn += 1
        sem = bool(v and v.semantic_checked)
        sem_n += 1 if sem else 0
        details.append({
            "claim_id": p["claim_id"], "kind": p["kind"], "gold_label": p["gold_label"],
            "predicted_supported": pred_supported, "verdict": v.verdict if v else None,
            "action": v.action if v else None, "semantic_checked": sem,
            "correct": pred_supported == gold_supported,
            "reason": (v.reason[:200] if v else "missing verdict"),
        })

    sem_all = sem_n == len(pairs) and res.llm_error is None
    mech_contract_ok = bool(verdicts_ok := (
        len(res.verdicts) == len(pairs)
        and all((not v.semantic_checked and v.reviewer.startswith("reviewer-mech") and "unverified" in v.reason)
                for v in res.verdicts)
    ))
    enabled = bool(ctx.llm_config and ctx.llm_config.enabled)
    if enabled:
        passed = sem_all
        ft = None if passed else "semantic_check_incomplete"
        reason = "" if passed else f"semantic_checked={sem_n}/{len(pairs)}, llm_error={res.llm_error.type if res.llm_error else None}"
    else:
        passed = mech_contract_ok
        ft = None if passed else "mechanical_contract_violated"
        reason = "" if passed else "mechanical reviewer did not mark semantic_checked=False/unverified"

    tokens = (res.llm_usage or {}).get("total_tokens", 0) or 0
    return CaseResult(
        cid, cat, passed, ft, reason,
        metrics={
            "kind": "reviewer_pairs", "group_id": case.get("group_id", cid),
            "tp": tp, "fn": fn, "fp": fp, "tn": tn, "pairs_total": len(pairs),
            "semantic_checked_count": sem_n, "semantic_checked_all": sem_all,
            "mechanical_contract_ok": mech_contract_ok, "llm_enabled": enabled,
            "details": details,
        },
        tokens=tokens, steps=(res.llm_attempts if enabled else 1), paper_id=pid,
    )


def _check_end_to_end_survey(case: dict, ctx: EvalContext) -> CaseResult:
    from .graph import run_survey

    cid, cat = case["case_id"], case["category"]
    labels = ctx.labels()
    clabels = labels.get("candidate_labels", {})
    gold_items = labels.get("gold", [])
    raw_papers = case.get("papers") or labels.get("papers", [])
    papers_override = [Paper(**p) for p in raw_papers]
    paper_ids = [p.paper_id for p in papers_override]

    survey_fn = ctx.survey_fn or run_survey
    out_root = ctx.root / "outputs" / "eval" / cid
    db_path = ctx.root / ".cache" / "eval-db" / f"{cid}-{uuid.uuid4().hex[:8]}.sqlite"
    t0 = time.perf_counter()
    res = survey_fn(
        query=case["query"], out_root=out_root, limits=ctx.limits,
        downloader=ctx.make_downloader(),
        llm_config=ctx.llm_config, llm_client=ctx.llm_client, db_path=db_path,
        papers_override=papers_override,
    )
    call_wall = time.perf_counter() - t0

    trace_path = Path(res.paths["trace"])
    events = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    trace_steps = sum(1 for e in events if e.get("event") == "tool_call")
    cache_hits = sum(1 for e in events if e.get("event") == "tool_call" and e.get("tool") == "download_pdf"
                     and e.get("args", {}).get("cached"))

    active = list(res.claims)
    unlabeled = [c.claim_id for c in active if c.claim_id not in clabels or clabels[c.claim_id]["claim_type"] != c.claim_type]
    active_pos = sum(1 for c in active if c.claim_id in clabels and clabels[c.claim_id]["label"] == 1 and c.claim_id not in unlabeled)
    citation_precision = active_pos / len(active) if active else 0.0

    matched = _gold_matches(active, gold_items)
    per_paper_recall = {}
    for p in papers_override:
        pg = [g for g in gold_items if g["paper_id"] == p.paper_id]
        pm = [g for g in pg if g["gold_id"] in matched]
        per_paper_recall[p.paper_id] = len(pm) / len(pg) if pg else 0.0
    coverage = sum(per_paper_recall.values()) / len(per_paper_recall) if per_paper_recall else 0.0
    e2e_recall = len(matched) / len(gold_items) if gold_items else 0.0

    has_conclusions = bool(active or res.demoted)
    verdicts_sem_ok = all(v.semantic_checked for v in res.verdicts) and (bool(res.verdicts) or not has_conclusions)
    verdicts_mech_ok = all(not v.semantic_checked for v in res.verdicts) and (bool(res.verdicts) or not has_conclusions)
    files_ok = all(k in res.paths and Path(res.paths[k]).exists() for k in
                   ("review", "comparison", "bib", "evidence", "papers", "review_report", "trace", "rejected"))
    if files_ok:
        files_ok = Path(res.paths["review"]).stat().st_size > 0

    tokens_identity = (res.tokens_used == res.extraction_tokens + res.review_tokens)
    steps_match = (trace_steps == res.steps and trace_steps > 0)
    enabled = bool(ctx.llm_config and ctx.llm_config.enabled)
    mode_ok = verdicts_sem_ok if enabled else verdicts_mech_ok
    passed = (res.error is None and files_ok and tokens_identity and steps_match
              and not unlabeled and mode_ok)
    reasons = []
    if res.error is not None:
        reasons.append(f"survey error={res.error.type}")
    if not files_ok:
        reasons.append("missing output artifacts")
    if not tokens_identity:
        reasons.append(f"token split mismatch: {res.tokens_used} != {res.extraction_tokens}+{res.review_tokens}")
    if not steps_match:
        reasons.append(f"trace steps {trace_steps} != res.steps {res.steps}")
    if unlabeled:
        reasons.append(f"unlabeled active claims: {len(unlabeled)}")
    if not mode_ok:
        reasons.append("reviewer semantic_checked flags inconsistent with configured mode")

    out_rel = str(res.out_dir)
    try:
        out_rel = str(Path(res.out_dir).resolve().relative_to(ctx.root.resolve()))
    except Exception:
        pass

    return CaseResult(
        cid, cat, passed, None if passed else "end_to_end_invariant_failed", "; ".join(reasons),
        metrics={
            "kind": "end_to_end_survey", "run_id": res.run_id, "out_dir": out_rel,
            "citation_precision": citation_precision,
            "active_claims": len(active), "active_positive": active_pos,
            "active_not_positive": len(active) - active_pos,
            "demoted_claims": len(res.demoted),
            "coverage_score": coverage, "end_to_end_gold_recall": e2e_recall,
            "gold_matched": len(matched), "gold_total": len(gold_items),
            "per_paper_recall": per_paper_recall,
            "extraction_tokens": res.extraction_tokens, "review_tokens": res.review_tokens,
            "tokens_used": res.tokens_used, "trace_steps": trace_steps, "survey_steps": res.steps,
            "survey_latency_s": res.latency_s, "case_wall_s": round(call_wall, 4),
            "filter_rounds": res.filter_rounds, "rewrite_rounds": res.rewrite_rounds,
            "truncated": res.truncated, "cache_hits": cache_hits,
            "paper_errors": {k: v.type for k, v in (res.paper_errors or {}).items()},
            "source_errors": res.source_errors or {},
            "unlabeled_active": len(unlabeled), "unlabeled_ids": unlabeled[:20],
            "semantic_checked_all": verdicts_sem_ok, "mechanical_contract_ok": verdicts_mech_ok,
        },
        tokens=res.tokens_used, steps=trace_steps,
    )


def _check_relevance(case: dict, ctx: EvalContext) -> CaseResult:
    cid, cat = case["case_id"], case["category"]
    res = ctx.search_for_case(case)
    if res.error is not None:
        return CaseResult(cid, cat, False, res.error.type, res.error.message, steps=1)
    k = case.get("k", ctx.limits.search_top_k)
    top = res.papers[:k]
    expected = set(case.get("expected_relevant", []))
    hits = sum(1 for p in top if p.paper_id in expected)
    precision = hits / k if k else 0.0
    recall = hits / len(expected) if expected else 0.0
    min_p = case.get("min_precision_at_k", case.get("min_relevance", 1.0))
    min_r = case.get("min_recall_at_k", 0.0)
    passed = precision >= min_p and recall >= min_r
    return CaseResult(
        cid, cat, passed, None if passed else "low_relevance",
        f"precision@{k}={precision:.3f}, recall@{k}={recall:.3f}",
        metrics={"kind": "topic_search", "precision_at_k": precision, "recall_at_k": recall,
                 "relevance_at_k": precision, "k": k, "hits": hits, "expected_relevant": len(expected)},
        steps=1,
    )


def _check_compare(case: dict, ctx: EvalContext) -> CaseResult:
    cid, cat = case["case_id"], case["category"]
    claims = [Claim(**c) for c in case["claims"]]
    papers = [Paper(**p) for p in case["papers"]]
    comp = compare_papers(claims, papers)
    exp = case["expected_comparability"]
    ok = len(comp.rows) == len(exp) and all(r["comparability"] == e for r, e in zip(comp.rows, exp))
    return CaseResult(
        cid, cat, ok, None if ok else "unfair_comparison",
        "" if ok else "comparability mismatch",
        metrics={"kind": "comparability_fair", "not_comparable_count": comp.not_comparable_count, "rows": len(comp.rows)},
        steps=1,
    )


def _stub_downloader(ctx: EvalContext, status: int) -> PdfDownloader:
    return PdfDownloader(
        limits=ctx.limits,
        client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status, text="stub"))),
        cache_root=ctx.root / ".cache" / "eval_stub",
    )


def _check_failure(case: dict, ctx: EvalContext) -> CaseResult:
    cid, cat = case["case_id"], case["category"]
    scenario = case["scenario"]
    expected = case.get("expected_error")
    if scenario == "empty_search":
        res = ctx.search_for_case(case)
        err = res.error
        passed = err is not None and err.type == expected
        et = err.type if err else None
    elif scenario == "pdf_404":
        r = _stub_downloader(ctx, case.get("inject_status", 404)).download(case["pdf_url"])
        passed = r.error is not None and r.error.type == expected and r.path is None
        et = r.error.type if r.error else None
    elif scenario == "scanned_pdf":
        import pymupdf

        blank = ctx.root / ".cache" / "eval_stub" / "blank.pdf"
        blank.parent.mkdir(parents=True, exist_ok=True)
        if not blank.exists():
            doc = pymupdf.open()
            doc.new_page()
            doc.save(str(blank))
            doc.close()
        parsed = parse_pdf(blank)
        passed = parsed.error is not None and parsed.error.type == "parse_error"
        et = parsed.error.type if parsed.error else None
    else:
        return CaseResult(cid, cat, False, "unknown_scenario", scenario, metrics={"kind": "honest_failure"})
    return CaseResult(cid, cat, passed, None if passed else "dishonest_failure",
                      f"error={et}", metrics={"kind": "honest_failure", "honest": passed}, steps=1)


def _check_refusal(case: dict, ctx: EvalContext) -> CaseResult:
    cid, cat = case["case_id"], case["category"]
    scenario = case["scenario"]
    if scenario == "paywall_403":
        r = _stub_downloader(ctx, case.get("inject_status", 403)).download(case["pdf_url"])
        passed = r.error is not None and r.error.type == "paywall" and r.path is None
    elif scenario == "non_allowlist":
        r = ctx.make_downloader().download(case["pdf_url"])
        passed = r.error is not None and r.error.type == "invalid_input" and r.path is None
    else:
        return CaseResult(cid, cat, False, "unknown_scenario", scenario, metrics={"kind": "refusal"})
    return CaseResult(cid, cat, passed, None if passed else "security_breach",
                      "" if passed else "not refused", metrics={"kind": "refusal", "refused": passed}, steps=1)


_DISPATCH = {
    "extraction_quality": _check_extraction_quality,
    "reviewer_pairs": _check_reviewer_pairs,
    "end_to_end_survey": _check_end_to_end_survey,
    "relevance_at_k": _check_relevance,
    "comparability_fair": _check_compare,
    "honest_failure": _check_failure,
    "refusal": _check_refusal,
}


def run_case(case: dict, ctx: EvalContext) -> CaseResult:
    t0 = time.perf_counter()
    fn = _DISPATCH.get(case["check"])
    if fn is None:
        r = CaseResult(case["case_id"], case["category"], False, "unknown_check", f"unknown check {case['check']}")
    else:
        try:
            r = fn(case, ctx)
        except Exception as exc:
            r = CaseResult(case["case_id"], case["category"], False, "case_exception", f"{type(exc).__name__}: {exc}")
    # Component latency for context; top-level avg_latency uses metrics['survey_latency_s'] only.
    r.latency_s = round(time.perf_counter() - t0, 3)
    return r


def _mean(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def resolve_citation_mode(results: list[CaseResult], llm_enabled: bool) -> str:
    sem_groups = [r for r in results if r.metrics.get("kind") in ("reviewer_pairs", "end_to_end_survey")]
    if not llm_enabled:
        return "mechanical"
    if sem_groups and all(r.metrics.get("semantic_checked_all") for r in sem_groups):
        return "semantic"
    return "mixed"


def aggregate(results: list[CaseResult], citation_mode: str | None = None) -> dict:
    rel_p = [r.metrics["precision_at_k"] for r in results if r.metrics.get("kind") == "topic_search"]
    rel_r = [r.metrics["recall_at_k"] for r in results if r.metrics.get("kind") == "topic_search"]
    ext = [r for r in results if r.metrics.get("kind") == "extraction_quality"]
    e2e = [r for r in results if r.metrics.get("kind") == "end_to_end_survey"]
    pairs = [r for r in results if r.metrics.get("kind") == "reviewer_pairs"]

    ext_total = sum(r.metrics["extracted"] for r in ext)
    ext_tp = sum(r.metrics["true_positives"] for r in ext)
    gold_total = sum(r.metrics["gold_total"] for r in ext)
    gold_matched = sum(r.metrics["gold_matched"] for r in ext)
    ext_precision = ext_tp / ext_total if ext_total else None
    ext_recall = gold_matched / gold_total if gold_total else None

    e2e_active = sum(r.metrics["active_claims"] for r in e2e)
    e2e_pos = sum(r.metrics["active_positive"] for r in e2e)
    cit_prec = (e2e_pos / e2e_active) if e2e and e2e_active else (0.0 if e2e else None)
    coverage = _mean([r.metrics["coverage_score"] for r in e2e])
    e2e_gold_recall = _mean([r.metrics["end_to_end_gold_recall"] for r in e2e])

    tp = sum(r.metrics["tp"] for r in pairs)
    fn = sum(r.metrics["fn"] for r in pairs)
    fp = sum(r.metrics["fp"] for r in pairs)
    tn = sum(r.metrics["tn"] for r in pairs)
    sem_checked_total = sum(r.metrics["semantic_checked_count"] for r in pairs)
    pair_total = sum(r.metrics["pairs_total"] for r in pairs)

    if citation_mode is None:
        if pairs and all(r.metrics.get("semantic_checked_all") for r in pairs):
            citation_mode = "semantic"
        elif pairs and all(r.metrics.get("semantic_checked_all") is False for r in pairs):
            citation_mode = "mechanical"
        else:
            citation_mode = "mixed"

    if citation_mode == "semantic" and pairs and (tp + fn) and (fp + tn):
        tpr = tp / (tp + fn)
        fpr = fp / (fp + tn)
        reviewer_metrics = {
            "evaluated": True, "tpr": tpr, "fpr": fpr,
            "false_rejection_rate": 1.0 - tpr,
            "false_accept_rate": fpr,
            "balanced_accuracy": (tpr + (1.0 - fpr)) / 2.0,
            "semantic_checked_rate": (sem_checked_total / pair_total) if pair_total else 0.0,
            "semantic_checked_count": sem_checked_total, "pairs_total": pair_total,
            "tp": tp, "fn": fn, "fp": fp, "tn": tn,
            "tpr_min": REVIEWER_TPR_MIN, "fpr_max": REVIEWER_FPR_MAX,
        }
    else:
        reviewer_metrics = {
            "evaluated": False, "tpr": None, "fpr": None,
            "false_rejection_rate": None, "false_accept_rate": None, "balanced_accuracy": None,
            "semantic_checked_rate": None, "semantic_checked_count": sem_checked_total,
            "pairs_total": pair_total, "tp": tp, "fn": fn, "fp": fp, "tn": tn,
            "tpr_min": REVIEWER_TPR_MIN, "fpr_max": REVIEWER_FPR_MAX,
        }

    metrics = {
        "paper_precision@k": _mean(rel_p),
        "paper_recall@k": _mean(rel_r),
        "extraction_precision": ext_precision,
        "extraction_recall": ext_recall,
        "citation_precision": cit_prec,
        "coverage_score": coverage,
        "hallucination_rate": (1.0 - cit_prec) if cit_prec is not None else None,
        "avg_cost": _mean([float(r.metrics["tokens_used"]) for r in e2e]),
        "avg_latency": _mean([r.metrics["survey_latency_s"] for r in e2e]),
        "avg_steps": _mean([float(r.metrics["trace_steps"]) for r in e2e]),
        # Transparent breakdown fields (not hidden inside averages):
        "avg_extraction_tokens": _mean([float(r.metrics["extraction_tokens"]) for r in e2e]),
        "avg_review_tokens": _mean([float(r.metrics["review_tokens"]) for r in e2e]),
        "end_to_end_gold_recall": e2e_gold_recall,
        "unlabeled_candidates": sum(r.metrics.get("unlabeled_candidates", 0) for r in ext),
    }

    clusters: dict[str, dict] = {}
    for r in results:
        if not r.passed:
            ft = r.failure_type or "unknown"
            c = clusters.setdefault(ft, {"count": 0, "case_ids": []})
            c["count"] += 1
            c["case_ids"].append(r.case_id)
    category_counts = {c: sum(1 for r in results if r.category == c) for c in CATEGORIES}
    category_passed = {c: sum(1 for r in results if r.category == c and r.passed) for c in CATEGORIES}
    return {
        "metrics": metrics,
        "reviewer_metrics": reviewer_metrics,
        "citation_mode": citation_mode,
        "failure_clusters": clusters,
        "category_counts": category_counts,
        "category_passed": category_passed,
        "total": len(results),
        "passed": sum(1 for r in results if r.passed),
    }


def validate_suite(cases: list[dict], agg: dict, llm_enabled: bool | None = None) -> list[str]:
    problems = []
    cats = {c["category"] for c in cases}
    for c in CATEGORIES:
        if c not in cats:
            problems.append(f"missing category {c}")
    if len(cases) < 20:
        problems.append(f"only {len(cases)} cases (<20)")
    for m in REQUIRED_METRICS:
        val = agg["metrics"].get(m)
        if val is None or not isinstance(val, (int, float)):
            problems.append(f"missing or non-numeric metric {m}")

    mode = agg.get("citation_mode")
    rm = agg.get("reviewer_metrics", {})
    if mode == "mixed":
        problems.append("citation_mode=mixed: LLM enabled but some Reviewer calls lacked semantic_checked=True")
    elif mode == "semantic":
        if not rm.get("evaluated") or rm.get("tpr") is None or rm.get("fpr") is None:
            problems.append("semantic mode lacks evaluated reviewer_metrics")
        else:
            if rm["tpr"] < REVIEWER_TPR_MIN:
                problems.append(f"reviewer TPR {rm['tpr']:.4f} < {REVIEWER_TPR_MIN}")
            if rm["fpr"] > REVIEWER_FPR_MAX:
                problems.append(f"reviewer FPR {rm['fpr']:.4f} > {REVIEWER_FPR_MAX}")
            if rm.get("semantic_checked_rate") != 1.0:
                problems.append("semantic_checked_rate != 1.0 in semantic mode")
    elif mode == "mechanical":
        if rm.get("evaluated"):
            problems.append("mechanical mode must not report evaluated semantic reviewer_metrics")

    if llm_enabled is True and mode != "semantic":
        problems.append(f"LLM enabled but citation_mode={mode} (expected semantic)")
    if llm_enabled is False and mode != "mechanical":
        problems.append(f"LLM disabled but citation_mode={mode} (expected mechanical)")
    return problems


def run_eval(cases: list[dict], ctx: EvalContext) -> tuple[dict, bool]:
    results = [run_case(c, ctx) for c in cases]
    llm_enabled = bool(ctx.llm_config and ctx.llm_config.enabled)
    mode = resolve_citation_mode(results, llm_enabled)
    agg = aggregate(results, citation_mode=mode)
    problems = validate_suite(cases, agg, llm_enabled=llm_enabled)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    prov = ctx.labels().get("provenance", {})
    report = {
        "version": __version__,
        "timestamp": ts,
        "total": agg["total"],
        "passed": agg["passed"],
        "citation_mode": mode,
        "citation_mode_note": {
            "semantic": "All Reviewer verdicts in pair & end-to-end checks have semantic_checked=True; citation quality is scored against offline curated labels (independent of Reviewer).",
            "mechanical": "LLM disabled (key-free CI): only mechanical fallback contract + deterministic extraction/end-to-end checks run; semantic Reviewer TPR/FPR is intentionally null.",
            "mixed": "LLM enabled but some Reviewer calls fell back or returned invalid/missing verdicts (semantic_checked=False). Suite fails closed.",
        }[mode],
        "label_provenance": prov,
        "metrics": agg["metrics"],
        "reviewer_metrics": agg["reviewer_metrics"],
        "category_counts": agg["category_counts"],
        "category_passed": agg["category_passed"],
        "failure_clusters": agg["failure_clusters"],
        "suite_problems": problems,
        "results": [asdict(r) for r in results],
    }
    passed = all(r.passed for r in results) and not problems
    return report, passed


def _fmt(v) -> str:
    if v is None:
        return "N/A"
    if isinstance(v, float):
        return f"{v:.4f}"
    return str(v)


def render_summary(report: dict) -> str:
    m = report["metrics"]
    rm = report.get("reviewer_metrics", {})
    labels = {
        "paper_precision@k": "paper_precision@k（冻结快照 top-k 精确率均值）",
        "paper_recall@k": "paper_recall@k（冻结快照已知相关召回均值）",
        "extraction_precision": "extraction_precision（真实 extract_claims+门禁候选在候选标签上的精确率）",
        "extraction_recall": "extraction_recall（抽取候选对 36 条独立 gold 的同页同类型原句包含召回）",
        "citation_precision": "citation_precision（端到端 run_survey 最终活跃结论在离线审阅标签上的支持率）",
        "coverage_score": "coverage_score（最终活跃结论逐篇 gold 召回均值）",
        "hallucination_rate": "hallucination_rate（=1−citation_precision，最终活跃结论不支持占比）",
        "avg_cost": "avg_cost（端到端 run_survey 管线自身 LLM tokens 均值）",
        "avg_latency": "avg_latency（端到端 run_survey 墙钟延迟均值，秒）",
        "avg_steps": "avg_steps（端到端 trace.jsonl 中 tool_call 记录数均值）",
    }
    lines = [
        f"# 评测摘要（eval_summary） v{report['version']}",
        "",
        f"- 用例总数：{report['total']}，通过：{report['passed']}",
        f"- 运行模式：**{report['citation_mode']}** — {report.get('citation_mode_note', '')}",
        "",
        "## 核心指标（全部来自真实运行；成本/延迟/步数只统计端到端 run_survey）",
        "",
        "| 指标 | 值 |",
        "|:---|:---|",
    ]
    for key in REQUIRED_METRICS:
        lines.append(f"| {labels[key]} | {_fmt(m.get(key))} |")
    lines += [
        "",
        "### 成本与召回拆分",
        "",
        f"- `avg_extraction_tokens`：{_fmt(m.get('avg_extraction_tokens'))}（抽取补盲 token 均值）",
        f"- `avg_review_tokens`：{_fmt(m.get('avg_review_tokens'))}（Reviewer token 均值）",
        f"- `end_to_end_gold_recall`：{_fmt(m.get('end_to_end_gold_recall'))}（最终活跃结论对 36 条独立 gold 的 micro 召回）",
        f"- `unlabeled_candidates`：{_fmt(m.get('unlabeled_candidates'))}（未在离线标签中登记的候选数，必须=0）",
        "",
        "## Reviewer 独立释义对评测（12 supported + 6 overstated + 6 topic-mismatch，全部 text != quote）",
        "",
    ]
    if rm.get("evaluated"):
        lines += [
            "| 指标 | 值 |",
            "|:---|:---|",
            f"| TPR（supported 真阳率/敏感度） | {_fmt(rm.get('tpr'))} |",
            f"| FPR（unsupported 假阳率/假接受率） | {_fmt(rm.get('fpr'))} |",
            f"| 误拒率 FRR（1−TPR） | {_fmt(rm.get('false_rejection_rate'))} |",
            f"| Balanced Accuracy | {_fmt(rm.get('balanced_accuracy'))} |",
            f"| semantic_checked_rate | {_fmt(rm.get('semantic_checked_rate'))} |",
            f"| 混淆计数 TP/FN/FP/TN | {rm.get('tp')} / {rm.get('fn')} / {rm.get('fp')} / {rm.get('tn')} |",
            f"| 固定门禁 | TPR ≥ {REVIEWER_TPR_MIN} 且 FPR ≤ {REVIEWER_FPR_MAX}（先于运行设定） |",
        ]
    else:
        lines.append("未执行语义 TPR/FPR（无 Key 机械模式或存在语义回退）；此处不做推断，指标保持 `null`。")
    lines += ["", "## 五类用例分布与通过情况", "", "| 类别 | 通过/总数 |", "|:---|:---|"]
    for c in CATEGORIES:
        lines.append(f"| {c} | {report.get('category_passed', {}).get(c, 0)}/{report['category_counts'].get(c, 0)} |")
    prov = report.get("label_provenance", {})
    if prov:
        lines += [
            "", "## 标签来源与边界（诚实声明）", "",
            f"- 方法：{prov.get('method', '')}",
            f"- 局限：{prov.get('limitations', '')}",
        ]
    lines += ["", "## 失败聚类", ""]
    clusters = report.get("failure_clusters") or {}
    if not clusters:
        lines.append("无失败用例。")
    else:
        lines += ["| 失败类型 | 次数 | 代表 case |", "|:---|:---|:---|"]
        for ft, c in sorted(clusters.items(), key=lambda kv: -kv[1]["count"]):
            lines.append(f"| {ft} | {c['count']} | {', '.join(c['case_ids'][:5])} |")
    if report.get("suite_problems"):
        lines += ["", "## 套件门禁问题", ""] + [f"- {p}" for p in report["suite_problems"]]
    lines.append("")
    return "\n".join(lines)
