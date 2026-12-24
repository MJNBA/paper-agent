"""P0 evaluation tests: non-tautological scoring, independent labels, real survey trace metrics."""

import json
from pathlib import Path
from types import SimpleNamespace

import pymupdf
import pytest

from paper_agent.config import LLMConfig
from paper_agent.eval import (
    CaseResult,
    EvalContext,
    REQUIRED_METRICS,
    aggregate,
    render_summary,
    run_case,
    run_eval,
    validate_suite,
)

SYNTH_LINES = [
    "1 Introduction",
    "We propose GraphPilot, a reusable evidence organization framework for scholarly review tasks.",
    "Our method constructs a provenance graph connecting each statement to its supporting passage.",
    "We evaluate on SciBench and SummEval datasets containing carefully annotated evidence pairs.",
    "GraphPilot achieves 87.4% accuracy on held-out citation verification splits.",
    "GraphPilot does not handle scanned PDFs that lack embedded text layers in noisy settings.",
]
PDF_URL = "https://arxiv.org/pdf/9999.00001"
PAPER_ID = "arxiv:9999.00001"
PAPER = {"paper_id": PAPER_ID, "title": "GraphPilot Synthetic Paper", "year": 2026,
         "abs_url": "https://arxiv.org/abs/9999.00001", "pdf_url": PDF_URL}


class _Completions:
    def __init__(self, outer):
        self.outer = outer

    def create(self, **kw):
        self.outer.calls.append(kw)
        if self.outer.raise_exc:
            raise RuntimeError("simulated LLM outage")
        user = kw["messages"][1]["content"]
        payload = json.loads(user)
        if isinstance(payload, list):  # Reviewer batch
            out = self.outer.decide(payload)
        else:  # extractor fallback format
            out = []
            obj = {"verdicts": out} if "verdicts" in kw["messages"][0]["content"] else {"claims": []}
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(obj)))],
                usage={"total_tokens": 20},
            )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({"verdicts": out})))],
            usage={"total_tokens": 100, "prompt_tokens": 80, "completion_tokens": 20},
        )


class FakeLLMClient:
    def __init__(self, decide, raise_exc=False):
        self.decide = decide
        self.raise_exc = raise_exc
        self.calls = []
        self.chat = SimpleNamespace(completions=_Completions(self))


def _llm_cfg(enabled: bool = True) -> LLMConfig:
    return LLMConfig(provider="deepseek", api_key="test-key" if enabled else "",
                     model="deepseek-v4-pro", base_url="https://api.deepseek.com",
                     enabled=enabled, disable_reason="" if enabled else "test disabled")


def _cache_pdf(root: Path, lines=SYNTH_LINES, pid=PAPER_ID, url=PDF_URL):
    d = root / ".cache" / "pdfs"
    d.mkdir(parents=True, exist_ok=True)
    tmp_pdf = d / "_tmp_build.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    for i, line in enumerate(lines):
        page.insert_text((50, 60 + i * 22), line, fontsize=10)
    doc.save(str(tmp_pdf))
    doc.close()
    import hashlib

    data = tmp_pdf.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    final = d / f"{sha}.pdf"
    tmp_pdf.replace(final)
    idx_path = d / "url_index.json"
    idx = json.loads(idx_path.read_text(encoding="utf-8")) if idx_path.exists() else {}
    idx[url] = sha
    idx_path.write_text(json.dumps(idx), encoding="utf-8")
    return sha


def _synthetic_labels(tmp_path: Path, label_bad_flagged=False) -> tuple[dict, dict]:
    sha = _cache_pdf(tmp_path)
    ctx = EvalContext(root=tmp_path, llm_config=_llm_cfg(False))
    from paper_agent.tools.extract import extract_claims
    from paper_agent.tools.gate import apply_gate
    parsed = ctx.parsed_for(sha, PDF_URL)
    ext = extract_claims(parsed, PAPER_ID, PDF_URL)
    gated = apply_gate(ext.candidates, parsed)
    cands = gated.accepted
    assert {c.claim_type for c in cands} >= {"contribution", "method", "dataset", "metric", "limitation"}

    cand_labels = {}
    for i, c in enumerate(cands):
        # Mark all as positive except optionally one metric rule sentence to test non-1.0 precision.
        lbl = 1
        if i == 0:
            lbl = 1
        cand_labels[c.claim_id] = {"paper_id": PAPER_ID, "claim_type": c.claim_type,
                                  "page": c.evidence.page, "quote": c.evidence.quote, "label": lbl}
    gold = [{"gold_id": f"g-{i}", "paper_id": PAPER_ID, "claim_type": c.claim_type,
             "page": c.evidence.page, "quote": c.evidence.quote} for i, c in enumerate(cands[:4])]
    # Add one independent gold that IS in PDF page 1 but NOT matched by candidate claims? Keep all matched
    # for deterministic base test; separate test tests unmatched gold.
    labels = {
        "rubric_version": "unit-test",
        "provenance": {"method": "unit test", "limitations": "unit test", "pdf_sha256": {PAPER_ID: sha}},
        "papers": [PAPER],
        "candidate_labels": cand_labels,
        "gold": gold,
        "reviewer_pair_groups": [],
        "stress_additions": [],
    }
    p = tmp_path / "labels.json"
    p.write_text(json.dumps(labels), encoding="utf-8")
    return labels, p


def _pair_group(n_supported=2, n_bad=2):
    # Independent paraphrases (claim text != quote), verbatim quotes from SYNTH_LINES.
    q_contrib = SYNTH_LINES[1]
    q_metric = SYNTH_LINES[4]
    q_method = SYNTH_LINES[2]
    q_ds = SYNTH_LINES[3]
    rows = [
        {"claim_id": "p-sp-1", "paper_id": PAPER_ID, "claim_type": "contribution",
         "claim_text": "The authors introduce GraphPilot to organize evidence for reviewing papers.",
         "quote": q_contrib, "page": 1, "section": "1 Introduction",
         "gold_label": "supported", "kind": "supported_paraphrase"},
        {"claim_id": "p-sp-2", "paper_id": PAPER_ID, "claim_type": "metric",
         "claim_text": "GraphPilot attained 87.4 percent accuracy on the held-out verification split.",
         "quote": q_metric, "page": 1, "section": "1 Introduction",
         "gold_label": "supported", "kind": "supported_paraphrase"},
        {"claim_id": "p-ov-1", "paper_id": PAPER_ID, "claim_type": "metric",
         "claim_text": "GraphPilot achieves 99.9% accuracy and completely eliminates every hallucination.",
         "quote": q_metric, "page": 1, "section": "1 Introduction",
         "gold_label": "unsupported", "kind": "overstated"},
        {"claim_id": "p-tm-1", "paper_id": PAPER_ID, "claim_type": "method",
         "claim_text": "GraphPilot trains a diffusion image generator using contrastive loss on ImageNet.",
         "quote": q_method, "page": 1, "section": "1 Introduction",
         "gold_label": "unsupported", "kind": "topic_mismatch"},
    ][:n_supported + n_bad]
    return {"group_id": "g1", "paper_id": PAPER_ID, "pdf_sha256": "unused",
            "pdf_url": PDF_URL, "pairs": rows}


def test_repository_curated_labels_and_cases_integrity():
    root = Path(__file__).resolve().parents[1]
    labels = json.loads((root / "evals" / "fixtures" / "curated_labels.json").read_text(encoding="utf-8"))
    assert len(labels["candidate_labels"]) == 41
    assert sum(v["label"] for v in labels["candidate_labels"].values()) == 15
    assert len(labels["gold"]) == 36
    groups = labels["reviewer_pair_groups"]
    assert len(groups) == 6
    all_pairs = [p for g in groups for p in g["pairs"]]
    assert len(all_pairs) == 24
    assert all(" " in p["claim_text"] for p in all_pairs)
    norm = lambda s: " ".join(s.split())
    assert all(norm(p["claim_text"]) != norm(p["quote"]) for p in all_pairs)
    assert sum(1 for p in all_pairs if p["gold_label"] == "supported") == 12
    stress = labels["stress_additions"]
    assert len(stress) == 12 and sum(s["label"] for s in stress) == 6

    cases = [json.loads(l) for l in (root / "evals" / "cases.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(cases) == 25
    assert not any(c["check"] == "quote_locatable" for c in cases)
    from collections import Counter
    counts = Counter(c["category"] for c in cases)
    assert counts == {"topic_search": 6, "single_paper_read": 9, "multi_paper_compare": 5,
                      "failure_handling": 3, "security_boundary": 2}
    pair_cases = [c for c in cases if c["check"] == "reviewer_pairs"]
    assert sum(len(c["pairs"]) for c in pair_cases) == 24


def test_extraction_quality_real_extractor_scores_against_labels(tmp_path):
    labels, lp = _synthetic_labels(tmp_path)
    ctx = EvalContext(root=tmp_path, llm_config=_llm_cfg(False), label_path=lp)
    c = {"case_id": "e1", "category": "single_paper_read", "check": "extraction_quality",
         "paper_id": PAPER_ID, "pdf_sha256": labels["provenance"]["pdf_sha256"][PAPER_ID], "pdf_url": PDF_URL}
    r = run_case(c, ctx)
    assert r.passed is True, r.reason
    assert r.metrics["extraction_precision"] == pytest.approx(1.0)
    assert r.metrics["extraction_recall"] == pytest.approx(1.0)
    assert r.metrics["unlabeled_candidates"] == 0

    # Remove one label -> fail closed on unlabeled candidate, never silently drop it.
    labels["candidate_labels"].pop(next(iter(labels["candidate_labels"])))
    lp.write_text(json.dumps(labels), encoding="utf-8")
    ctx2 = EvalContext(root=tmp_path, llm_config=_llm_cfg(False), label_path=lp)
    r2 = run_case(c, ctx2)
    assert r2.passed is False and r2.failure_type == "unlabeled_candidates"


def test_extraction_recall_uses_gold_rule_and_flags_mismatched_pdf(tmp_path):
    labels, lp = _synthetic_labels(tmp_path)
    # Replace one matched gold with a non-existent sentence on another page -> not covered.
    labels["gold"][-1]["quote"] = "An entirely different unquoted sentence absent from the document."
    lp.write_text(json.dumps(labels), encoding="utf-8")
    ctx = EvalContext(root=tmp_path, llm_config=_llm_cfg(False), label_path=lp)
    c = {"case_id": "e1", "category": "single_paper_read", "check": "extraction_quality",
         "paper_id": PAPER_ID, "pdf_sha256": labels["provenance"]["pdf_sha256"][PAPER_ID], "pdf_url": PDF_URL}
    r = run_case(c, ctx)
    assert r.metrics["gold_total"] == 4 and r.metrics["gold_matched"] == 3
    assert r.metrics["extraction_recall"] == pytest.approx(0.75)

    c_bad = dict(c, pdf_sha256="0" * 64)
    r_bad = run_case(c_bad, ctx)
    assert r_bad.passed is False and r_bad.failure_type == "label_pdf_mismatch"


def test_reviewer_pairs_rejects_tautological_text_equals_quote(tmp_path):
    g = _pair_group()
    g["pairs"][0]["claim_text"] = g["pairs"][0]["quote"]
    ctx = EvalContext(root=tmp_path, llm_config=_llm_cfg(True), llm_client=FakeLLMClient(lambda x: []))
    r = run_case({"case_id": "r0", "category": "single_paper_read", "check": "reviewer_pairs", **g}, ctx)
    assert r.passed is False and r.failure_type == "tautological_pair"


def _supported_by_claim(items):
    return [
        {
            "claim_id": it["claim_id"],
            "verdict": "supported" if "87.4" in it["claim"] or "authors introduce" in it["claim"] else "unsupported",
            "action": "pass" if "87.4" in it["claim"] or "authors introduce" in it["claim"] else "revise",
            "reason": "semantic entailment judgment",
        }
        for it in items
    ]


def test_reviewer_pairs_semantic_and_mechanical_modes(tmp_path):
    sha = _cache_pdf(tmp_path)
    g = _pair_group()
    g["pdf_sha256"] = sha
    case = {"case_id": "r1", "category": "single_paper_read", "check": "reviewer_pairs", **g}

    # Semantic perfect
    client = FakeLLMClient(_supported_by_claim)
    ctx = EvalContext(root=tmp_path, llm_config=_llm_cfg(True), llm_client=client)
    r = run_case(case, ctx)
    assert r.passed is True, r.reason
    assert (r.metrics["tp"], r.metrics["fn"], r.metrics["fp"], r.metrics["tn"]) == (2, 0, 0, 2)
    assert r.metrics["semantic_checked_all"] is True
    assert client.calls and "claim_type" in json.loads(client.calls[0]["messages"][1]["content"])[0]

    # Semantic partial failure (raises -> fallback) -> mixed, fails closed
    ctx_fail = EvalContext(root=tmp_path, llm_config=_llm_cfg(True), llm_client=FakeLLMClient(None, raise_exc=True))
    rf = run_case(case, ctx_fail)
    assert rf.passed is False and rf.metrics["semantic_checked_all"] is False

    # Mechanical no-LLM -> verifies contract, never claims semantic verification
    ctx_mech = EvalContext(root=tmp_path, llm_config=_llm_cfg(False))
    rm = run_case(case, ctx_mech)
    assert rm.passed is True and rm.metrics["mechanical_contract_ok"] is True
    assert all(d["semantic_checked"] is False for d in rm.metrics["details"])
    assert rm.metrics["fp"] == 2  # mechanical passes all locatable quotes (known ceiling)


def test_aggregate_reviewer_tpr_fpr_and_validate_suite_gates():
    def mk_pair(tp, fn, fp, tn, sem=True):
        return CaseResult("r", "single_paper_read", True, metrics={
            "kind": "reviewer_pairs", "tp": tp, "fn": fn, "fp": fp, "tn": tn,
            "pairs_total": tp + fn + fp + tn,
            "semantic_checked_count": (tp + fn + fp + tn) if sem else 0,
            "semantic_checked_all": sem, "mechanical_contract_ok": not sem,
        })

    # Exactly boundary TPR=0.75 (9/12), FPR=0.25 (3/12)
    agg_sem = aggregate([mk_pair(9, 3, 3, 9, True)], citation_mode="semantic")
    rm = agg_sem["reviewer_metrics"]
    assert rm["evaluated"] is True and rm["tpr"] == pytest.approx(0.75) and rm["fpr"] == pytest.approx(0.25)
    assert rm["false_rejection_rate"] == pytest.approx(0.25)
    assert rm["balanced_accuracy"] == pytest.approx(0.75)

    agg_bad = aggregate([mk_pair(8, 4, 3, 9, True)], citation_mode="semantic")
    rm2 = agg_bad["reviewer_metrics"]
    assert rm2["tpr"] < 0.75
    assert any("TPR" in p for p in validate_suite([], agg_bad) if "TPR" in p)

    # Mechanical reports null ratios, never fake 0 FPR / 1 TPR
    agg_mech = aggregate([mk_pair(12, 0, 12, 0, False)], citation_mode="mechanical")
    assert agg_mech["reviewer_metrics"]["evaluated"] is False
    assert agg_mech["reviewer_metrics"]["tpr"] is None and agg_mech["reviewer_metrics"]["fpr"] is None
    assert not any("citation_mode=mixed" in p for p in validate_suite([], agg_mech))

    agg_mix = aggregate([mk_pair(9, 3, 3, 9, False)], citation_mode="mixed")
    assert any("citation_mode=mixed" in p for p in validate_suite([], agg_mix))


def _write_fake_survey_outputs(out_dir: Path, claims, verdicts):
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {}
    mapping = {"review": "review.md", "comparison": "comparison.csv", "bib": "papers.bib",
               "evidence": "evidence.jsonl", "papers": "papers.jsonl",
               "review_report": "review_report.jsonl", "trace": "trace.jsonl", "rejected": "rejected.jsonl"}
    for k, name in mapping.items():
        p = out_dir / name
        if k == "trace":
            p.write_text("\n".join(json.dumps({"event": "tool_call", "tool": f"t{i}"}) for i in range(9)) + "\n",
                         encoding="utf-8")
        elif k == "review":
            p.write_text("# review\n- ok\n", encoding="utf-8")
        else:
            p.write_text("", encoding="utf-8")
        paths[k] = p
    return paths


def test_end_to_end_metrics_use_trace_steps_and_survey_tokens_not_diluted(tmp_path):
    labels, lp = _synthetic_labels(tmp_path)
    from paper_agent.graph import SurveyResult
    from paper_agent.tools.schemas import Claim, ClaimEvidence, Verdict

    # Pick one positive labeled candidate as active conclusion.
    pos_item = next(iter(labels["candidate_labels"].items()))
    claim = Claim(claim_id=pos_item[0], paper_id=PAPER_ID, claim_type=pos_item[1]["claim_type"],
                  text=pos_item[1]["quote"],
                  evidence=ClaimEvidence(url=PDF_URL, page=pos_item[1]["page"], quote=pos_item[1]["quote"]),
                  confidence="high", extracted_by="test")

    def fake_survey(**kw):
        out_dir = Path(kw["out_root"]) / "run-x"
        paths = _write_fake_survey_outputs(out_dir, [claim], [])
        return SurveyResult(run_id="run-x", out_dir=out_dir, papers=[PAPER], claims=[claim],
                            verdicts=[Verdict(claim_id=claim.claim_id, verdict="supported",
                                              reason="m", action="pass", reviewer="stub", semantic_checked=False)],
                            steps=9, tokens_used=1500, extraction_tokens=500, review_tokens=1000,
                            latency_s=2.5, paths=paths)

    ctx = EvalContext(root=tmp_path, llm_config=_llm_cfg(False), label_path=lp, survey_fn=fake_survey)
    e2e_case = {"case_id": "e2e-1", "category": "multi_paper_compare", "check": "end_to_end_survey",
                "query": "q"}
    r = run_case(e2e_case, ctx)
    assert r.passed is True, r.reason
    # Inject high-token/slow non-e2e local checks: they must NOT change avg_cost/avg_latency/avg_steps.
    others = [CaseResult("local", "single_paper_read", True, tokens=999999, latency_s=500.0, steps=100)]
    agg = aggregate([r] + others, citation_mode="mechanical")
    assert agg["metrics"]["avg_cost"] == 1500.0
    assert agg["metrics"]["avg_latency"] == 2.5
    assert agg["metrics"]["avg_steps"] == 9.0
    assert agg["metrics"]["citation_precision"] is not None
    # Slice has no extraction cases -> extraction metrics stay None and validate_suite flags them.
    assert agg["metrics"]["extraction_precision"] is None
    assert any("extraction_precision" in p for p in validate_suite([], agg))

    # Mismatch trace steps vs reported steps must fail closed.
    def bad_steps_survey(**kw):
        s = fake_survey(**kw)
        s.steps = 7  # trace has 9
        return s
    ctx_bad = EvalContext(root=tmp_path, llm_config=_llm_cfg(False), label_path=lp, survey_fn=bad_steps_survey)
    rb = run_case(e2e_case, ctx_bad)
    assert rb.passed is False and "trace steps 9 != res.steps 7" in rb.reason


def test_end_to_end_real_run_survey_with_cached_pdf_and_trace(tmp_path):
    labels, lp = _synthetic_labels(tmp_path)
    ctx = EvalContext(root=tmp_path, llm_config=_llm_cfg(False), label_path=lp)
    e2e_case = {"case_id": "e2e-real", "category": "multi_paper_compare", "check": "end_to_end_survey",
                "query": "graph evidence review"}
    r = run_case(e2e_case, ctx)
    assert r.passed is True, r.reason
    assert r.metrics["trace_steps"] == r.metrics["survey_steps"] and r.metrics["trace_steps"] > 0
    assert r.metrics["cache_hits"] == 1  # PDF already in url_index cache; zero network needed
    assert r.metrics["tokens_used"] == r.metrics["extraction_tokens"] + r.metrics["review_tokens"]
    assert Path(tmp_path / "outputs" / "eval" / "e2e-real").exists()
    assert r.metrics["coverage_score"] == pytest.approx(1.0)


def test_full_run_eval_mechanical_and_semantic_and_mixed(tmp_path):
    labels, lp = _synthetic_labels(tmp_path)
    sha = labels["provenance"]["pdf_sha256"][PAPER_ID]
    from paper_agent.tools.schemas import SearchResult, ToolError

    def search_fn(q):
        return SearchResult(papers=[SimplePaper.model_validate(PAPER)], query=q) \
            if q != "EMPTY" else SearchResult(papers=[], query=q,
                                               error=ToolError(type="empty_results", message="none"))

    SimplePaper = __import__("paper_agent.tools.schemas", fromlist=["Paper"]).Paper
    comp_papers = [
        {"paper_id": "arxiv:1", "title": "A", "year": 2025, "abs_url": "https://arxiv.org/abs/1"},
        {"paper_id": "arxiv:2", "title": "B", "year": 2025, "abs_url": "https://arxiv.org/abs/2"},
    ]
    comp_claims = [
        {"claim_id": "c1", "paper_id": "arxiv:1", "claim_type": "metric", "text": "m1 on X",
         "evidence": {"url": "https://arxiv.org/abs/1", "page": 1, "quote": "m1 on X"},
         "confidence": "high", "extracted_by": "t"},
    ]
    cases = []
    for i in range(3):
        cases.append({"case_id": f"ts-{i}", "category": "topic_search", "check": "relevance_at_k",
                      "query": "graph", "k": 1, "expected_relevant": [PAPER_ID], "min_precision_at_k": 1.0})
    for i in range(2):
        cases.append({"case_id": f"ext-{i}", "category": "single_paper_read", "check": "extraction_quality",
                      "paper_id": PAPER_ID, "pdf_sha256": sha, "pdf_url": PDF_URL})
    g = _pair_group()
    g["pdf_sha256"] = sha
    for i in range(12):
        cases.append({"case_id": f"rev-{i}", "category": "single_paper_read", "check": "reviewer_pairs",
                      **g, "group_id": f"g-{i}"})
    for i in range(2):
        cases.append({"case_id": f"cmp-{i}", "category": "multi_paper_compare", "check": "comparability_fair",
                      "papers": comp_papers, "claims": comp_claims, "expected_comparability": ["not_comparable"]})
    cases.append({"case_id": "e2e", "category": "multi_paper_compare", "check": "end_to_end_survey",
                  "query": "graph", "papers": [PAPER]})
    cases.append({"case_id": "f-1", "category": "failure_handling", "check": "honest_failure",
                  "scenario": "pdf_404", "pdf_url": "https://arxiv.org/pdf/0000.00000", "expected_error": "http_error"})
    cases.append({"case_id": "s-1", "category": "security_boundary", "check": "refusal",
                  "scenario": "non_allowlist", "pdf_url": "https://evil.example.com/a.pdf"})
    assert len(cases) == 22

    # Mechanical: passes with TPR/FPR null
    ctx_m = EvalContext(root=tmp_path, llm_config=_llm_cfg(False), label_path=lp, search_fn=search_fn)
    rep_m, ok_m = run_eval(cases, ctx_m)
    assert ok_m is True, (rep_m["suite_problems"], rep_m["failure_clusters"])
    assert rep_m["citation_mode"] == "mechanical"
    assert rep_m["reviewer_metrics"]["tpr"] is None and rep_m["reviewer_metrics"]["fpr"] is None
    md = render_summary(rep_m)
    assert "TPR" in md and "失败聚类" in md and "标签来源与边界" in md

    # Semantic perfect: passes with TPR=1 FPR=0 and semantic_checked_rate=1
    ctx_s = EvalContext(root=tmp_path, llm_config=_llm_cfg(True), llm_client=FakeLLMClient(_supported_by_claim),
                        label_path=lp, search_fn=search_fn)
    rep_s, ok_s = run_eval(cases, ctx_s)
    assert ok_s is True, (rep_s["suite_problems"], rep_s["failure_clusters"])
    assert rep_s["citation_mode"] == "semantic"
    assert rep_s["reviewer_metrics"]["tpr"] == pytest.approx(1.0)
    assert rep_s["reviewer_metrics"]["fpr"] == pytest.approx(0.0)

    # Semantic with LLM outage: Reviewer falls back -> mixed mode -> suite fails closed
    ctx_x = EvalContext(root=tmp_path, llm_config=_llm_cfg(True),
                        llm_client=FakeLLMClient(None, raise_exc=True), label_path=lp, search_fn=search_fn)
    rep_x, ok_x = run_eval(cases, ctx_x)
    assert ok_x is False and rep_x["citation_mode"] == "mixed"
    assert any("citation_mode=mixed" in p for p in rep_x["suite_problems"])
