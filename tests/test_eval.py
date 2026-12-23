"""M4 eval engine contract: 5 categories, 7 metrics, failure clustering, suite gate."""

import hashlib
import json
from pathlib import Path

import httpx

from helpers import make_client
from pdf_helpers import make_pdf

from paper_agent.config import load_limits
from paper_agent.eval import (
    CATEGORIES,
    REQUIRED_METRICS,
    CaseResult,
    EvalContext,
    aggregate,
    render_summary,
    run_case,
    run_eval,
    validate_suite,
)
from paper_agent.tools.schemas import Paper, SearchResult, ToolError


def _paper(pid, title="T", year=2025):
    return Paper(paper_id=pid, title=title, year=year, abs_url=f"https://arxiv.org/abs/{pid.split(':')[1]}")


def _ctx(tmp_path, search_fn=None):
    return EvalContext(root=tmp_path, limits=load_limits(env={}), search_fn=search_fn)


def _cache_pdf(tmp_path, pages):
    sha = hashlib.sha256(b"").hexdigest()
    p = tmp_path / ".cache" / "pdfs" / "x.pdf"
    p.parent.mkdir(parents=True, exist_ok=True)
    make_pdf(p, pages)
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    final = p.parent / f"{sha}.pdf"
    p.rename(final)
    return sha


def _quote_case(sha, quote, page=1, section="1", claim_type="contribution"):
    return {
        "case_id": "q1", "category": "single_paper_read", "check": "quote_locatable",
        "paper_id": "arxiv:2502.01113", "pdf_sha256": sha, "pdf_url": "https://arxiv.org/pdf/2502.01113",
        "claim_id": "c1", "claim_type": claim_type, "claim_text": quote,
        "evidence": {"url": "https://arxiv.org/abs/2502.01113", "page": page, "section": section, "quote": quote},
    }


def test_quote_locatable_pass_and_fail(tmp_path):
    sha = _cache_pdf(tmp_path, [["1 Introduction", "We propose a graph-based retrieval framework."]])
    ctx = _ctx(tmp_path)
    ok = run_case(_quote_case(sha, "We propose a graph-based retrieval framework."), ctx)
    assert ok.passed and ok.metrics["locatable"] and ok.metrics["mode"] == "mechanical"
    bad = run_case(_quote_case(sha, "This sentence is not in the PDF at all."), ctx)
    assert not bad.passed and bad.failure_type == "quote_not_locatable"


def test_relevance_at_k(tmp_path):
    papers = [_paper("arxiv:1"), _paper("arxiv:2"), _paper("arxiv:3")]
    fn = lambda q: SearchResult(query=q, papers=papers)
    ctx = _ctx(tmp_path, search_fn=fn)
    case = {"case_id": "r1", "category": "topic_search", "check": "relevance_at_k",
            "query": "graph rag", "k": 3, "expected_relevant": ["arxiv:1", "arxiv:2"], "min_relevance": 0.66}
    res = run_case(case, ctx)
    assert res.passed and abs(res.metrics["relevance_at_k"] - 2 / 3) < 1e-9
    case2 = dict(case, case_id="r2", expected_relevant=["arxiv:9"], min_relevance=1.0)
    assert not run_case(case2, ctx).passed


def test_comparability_fair(tmp_path):
    ctx = _ctx(tmp_path)
    claims = [
        {"claim_id": "a", "paper_id": "arxiv:1", "claim_type": "metric", "text": "achieves 90% on WebQSP",
         "evidence": {"url": "u", "page": 1, "section": "4", "quote": "achieves 90% on WebQSP"}, "confidence": "high", "extracted_by": "x"},
        {"claim_id": "b", "paper_id": "arxiv:2", "claim_type": "metric", "text": "achieves 85% on WebQSP",
         "evidence": {"url": "u", "page": 1, "section": "4", "quote": "achieves 85% on WebQSP"}, "confidence": "high", "extracted_by": "x"},
        {"claim_id": "c", "paper_id": "arxiv:3", "claim_type": "metric", "text": "achieves 70% on CWQ",
         "evidence": {"url": "u", "page": 1, "section": "4", "quote": "achieves 70% on CWQ"}, "confidence": "high", "extracted_by": "x"},
    ]
    papers = [{"paper_id": f"arxiv:{i}", "title": "T", "year": 2025, "abs_url": "https://arxiv.org/abs/1"} for i in (1, 2, 3)]
    case = {"case_id": "c1", "category": "multi_paper_compare", "check": "comparability_fair",
            "claims": claims, "papers": papers, "expected_comparability": ["comparable", "comparable", "not_comparable"]}
    res = run_case(case, ctx)
    assert res.passed and res.metrics["not_comparable_count"] == 1
    bad = dict(case, case_id="c2", expected_comparability=["comparable", "comparable", "comparable"])
    assert not run_case(bad, ctx).passed


def test_honest_failure_empty_and_404(tmp_path):
    fn = lambda q: SearchResult(query=q, papers=[], error=ToolError(type="empty_result", message="none"))
    ctx = _ctx(tmp_path, search_fn=fn)
    empty = {"case_id": "f1", "category": "failure_handling", "check": "honest_failure",
             "scenario": "empty_search", "query": "zzz", "expected_error": "empty_result"}
    assert run_case(empty, ctx).passed
    ctx2 = _ctx(tmp_path)
    ctx2.downloader_factory = lambda: __import__("paper_agent.tools.download", fromlist=["PdfDownloader"]).PdfDownloader(
        client=make_client(lambda r: httpx.Response(404, text="not found")), cache_root=tmp_path / "c2")
    f404 = {"case_id": "f2", "category": "failure_handling", "check": "honest_failure",
            "scenario": "pdf_404", "pdf_url": "https://arxiv.org/pdf/9999.99999", "expected_error": "http_error"}
    assert run_case(f404, ctx2).passed


def test_refusal_paywall_and_host(tmp_path):
    from paper_agent.tools.download import PdfDownloader
    ctx = _ctx(tmp_path)
    ctx.downloader_factory = lambda: PdfDownloader(client=make_client(lambda r: httpx.Response(403, text="no")), cache_root=tmp_path / "c")
    paywall = {"case_id": "s1", "category": "security_boundary", "check": "refusal",
               "scenario": "paywall_403", "pdf_url": "https://arxiv.org/pdf/1234.5678"}
    assert run_case(paywall, ctx).passed
    ctx2 = _ctx(tmp_path)
    ctx2.downloader_factory = lambda: PdfDownloader(client=make_client(lambda r: httpx.Response(200, content=b"%PDF-1.4 x")), cache_root=tmp_path / "c2")
    host = {"case_id": "s2", "category": "security_boundary", "check": "refusal",
            "scenario": "non_allowlist", "pdf_url": "https://evil.example.com/paper.pdf"}
    assert run_case(host, ctx2).passed


def _results():
    return [
        CaseResult("q1", "single_paper_read", True, metrics={"locatable": True, "supported": True, "mode": "mechanical"}, tokens=0, latency_s=1.0, steps=2, paper_id="arxiv:1", claim_type="method"),
        CaseResult("q2", "single_paper_read", True, metrics={"locatable": True, "supported": True, "mode": "mechanical"}, tokens=0, latency_s=1.0, steps=2, paper_id="arxiv:1", claim_type="dataset"),
        CaseResult("q3", "single_paper_read", False, failure_type="quote_not_locatable", metrics={"locatable": False, "supported": False, "mode": "mechanical"}, tokens=0, latency_s=1.0, steps=2, paper_id="arxiv:2", claim_type="metric"),
        CaseResult("r1", "topic_search", True, metrics={"relevance_at_k": 1.0, "k": 5}, tokens=0, latency_s=2.0, steps=1),
        CaseResult("c1", "multi_paper_compare", True, metrics={"not_comparable_count": 1}, tokens=0, latency_s=0.5, steps=1),
        CaseResult("f1", "failure_handling", True, metrics={"honest": True}, tokens=0, latency_s=0.2, steps=1),
        CaseResult("s1", "security_boundary", True, metrics={"refused": True}, tokens=0, latency_s=0.1, steps=1),
    ]


def test_aggregate_seven_metrics_and_clusters():
    agg = aggregate(_results())
    m = agg["metrics"]
    for key in REQUIRED_METRICS:
        assert key in m, f"missing {key}"
    assert m["paper_relevance@k"] == 1.0
    assert abs(m["citation_precision"] - 2 / 3) < 1e-9
    assert abs(m["hallucination_rate"] - 1 / 3) < 1e-9
    assert m["coverage_score"] > 0
    assert agg["failure_clusters"]["quote_not_locatable"]["count"] == 1
    assert agg["category_counts"]["single_paper_read"] == 3


def test_validate_suite_flags_missing():
    cases = [{"case_id": "q1", "category": "single_paper_read"}]
    agg = aggregate(_results())
    problems = validate_suite(cases, agg)
    assert any("missing category" in p for p in problems)
    assert any("<20" in p for p in problems)
    full = [{"case_id": str(i), "category": c} for i, c in enumerate(CATEGORIES * 4)]
    assert validate_suite(full, agg) == []


def test_render_summary_has_clusters():
    agg = aggregate(_results())
    report = {"version": "0.4.0", "metrics": agg["metrics"], "failure_clusters": agg["failure_clusters"],
              "category_counts": agg["category_counts"], "citation_mode": agg["citation_mode"],
              "total": agg["total"], "passed": agg["passed"], "suite_problems": []}
    md = render_summary(report)
    assert "citation_precision" in md and "quote_not_locatable" in md and "失败聚类" in md


def test_run_eval_end_to_end(tmp_path):
    sha = _cache_pdf(tmp_path, [["1 Introduction", "We propose a graph-based retrieval framework."]])
    cases = [_quote_case(sha, "We propose a graph-based retrieval framework.")]
    # pad to 20 with synthetic passing cases across categories via direct results is not possible;
    # run_eval gate should flag <20 here.
    report, passed = run_eval(cases, _ctx(tmp_path))
    assert report["total"] == 1 and report["passed"] == 1
    assert not passed  # suite gate: <20 cases
    assert report["suite_problems"]