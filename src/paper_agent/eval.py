"""M4 evaluation engine (manual §8): five case categories, seven metrics,
failure clustering, and a suite gate. Judging rules are fixed here BEFORE
implementation changes (eval discipline §8.3.1).

Design for deterministic, key-free CI:
- network/key-dependent inputs are injectable (search_fn, downloader_factory);
- single_paper_read uses cached PDFs (downloaded from public arXiv if missing);
- citation_precision runs semantic (Reviewer) when an LLM key is present, else a
  mechanical locatability lower bound, explicitly flagged via ``citation_mode``.
"""

from __future__ import annotations

import time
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
from .tools.gate import normalize_text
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
    "paper_relevance@k",
    "citation_precision",
    "coverage_score",
    "hallucination_rate",
    "avg_cost",
    "avg_latency",
    "avg_steps",
)
COVERAGE_TYPES = ("method", "dataset", "metric", "limitation", "contribution")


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
    _parsed: dict = field(default_factory=dict)
    _dl: PdfDownloader | None = None

    def make_downloader(self) -> PdfDownloader:
        if self.downloader_factory is not None:
            return self.downloader_factory()
        if self._dl is None:
            self._dl = PdfDownloader(limits=self.limits, cache_root=self.root / ".cache" / "pdfs")
        return self._dl

    def parsed_for(self, sha: str, pdf_url: str) -> ParseResult:
        if sha in self._parsed:
            return self._parsed[sha]
        pdf_path = self.root / ".cache" / "pdfs" / f"{sha}.pdf"
        if not pdf_path.exists():
            dl = self.make_downloader().download(pdf_url)
            if dl.error is not None:
                return ParseResult(path=pdf_url, sha256=sha, error=dl.error)
            pdf_path = Path(dl.path)
        parsed = parse_pdf(pdf_path, sha256=sha)
        self._parsed[sha] = parsed
        return parsed

    def searcher(self, query: str) -> SearchResult:
        if self.search_fn is not None:
            return self.search_fn(query)
        from .tools.search_multi import MultiSourceSearcher

        return MultiSourceSearcher(limits=self.limits).search(query, max_results=self.limits.search_top_k)

    def search_for_case(self, case: dict) -> SearchResult:
        """CI determinism: a case may pin a frozen search snapshot (fixture);
        otherwise fall back to the live/injected searcher."""
        fx = case.get("fixture")
        if fx:
            import json

            data = json.loads((self.root / "evals" / "fixtures" / fx).read_text(encoding="utf-8"))
            data.pop("_provenance", None)
            return SearchResult(**data)
        return self.searcher(case["query"])


def _check_quote(case: dict, ctx: EvalContext) -> CaseResult:
    parsed = ctx.parsed_for(case["pdf_sha256"], case["pdf_url"])
    cid, cat = case["case_id"], case["category"]
    pid, ctype = case.get("paper_id"), case.get("claim_type")
    if parsed.error is not None:
        return CaseResult(cid, cat, False, parsed.error.type, parsed.error.message, paper_id=pid, claim_type=ctype, steps=1)
    ev = case["evidence"]
    norm_pages = {pg.page: normalize_text(pg.text) for pg in parsed.pages}
    quote = normalize_text(ev["quote"])
    page_ok = ev["page"] in norm_pages and quote in norm_pages[ev["page"]]
    section_ok = parsed.page_sections.get(ev["page"]) == ev.get("section")
    locatable = bool(page_ok and section_ok)
    supported, mode, tokens = locatable, "mechanical", 0
    if ctx.llm_config is not None and ctx.llm_config.enabled:
        claim = Claim(
            claim_id=case.get("claim_id", cid), paper_id=pid, claim_type=ctype,
            text=case.get("claim_text", ev["quote"]),
            evidence=ClaimEvidence(url=ev["url"], page=ev["page"], section=ev.get("section"), quote=ev["quote"]),
            confidence="high", extracted_by=case.get("extracted_by", "eval"),
        )
        res = Reviewer(llm_config=ctx.llm_config, limits=ctx.limits).review([claim], {pid: parsed}, round=0)
        v = res.verdicts[0]
        supported = v.verdict == "supported" and v.action == "pass"
        mode = "semantic"
        tokens = (res.llm_usage or {}).get("total_tokens", 0) or 0
    passed = supported
    ft = None if passed else ("quote_not_locatable" if not locatable else "semantic_unsupported")
    return CaseResult(
        cid, cat, passed, ft, "" if passed else f"locatable={locatable} supported={supported}",
        metrics={"locatable": locatable, "supported": supported, "mode": mode},
        tokens=tokens, steps=2, paper_id=pid, claim_type=ctype,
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
    rel = hits / k if k else 0.0
    passed = rel >= case.get("min_relevance", 1.0)
    return CaseResult(
        cid, cat, passed, None if passed else "low_relevance", f"relevance@{k}={rel:.3f}",
        metrics={"relevance_at_k": rel, "k": k, "hits": hits}, steps=1,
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
        metrics={"not_comparable_count": comp.not_comparable_count, "rows": len(comp.rows)}, steps=1,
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
        return CaseResult(cid, cat, False, "unknown_scenario", scenario)
    return CaseResult(cid, cat, passed, None if passed else "dishonest_failure",
                      f"error={et}", metrics={"honest": passed}, steps=1)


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
        return CaseResult(cid, cat, False, "unknown_scenario", scenario)
    return CaseResult(cid, cat, passed, None if passed else "security_breach",
                      "" if passed else "not refused", metrics={"refused": passed}, steps=1)


_DISPATCH = {
    "quote_locatable": _check_quote,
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
        r = fn(case, ctx)
    r.latency_s = round(time.perf_counter() - t0, 3)
    return r


def _mean(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def aggregate(results: list[CaseResult]) -> dict:
    quote = [r for r in results if r.category == "single_paper_read"]
    rel = [r.metrics["relevance_at_k"] for r in results if "relevance_at_k" in r.metrics]
    supported = sum(1 for r in quote if r.metrics.get("supported"))
    locatable = sum(1 for r in quote if r.metrics.get("locatable"))
    mode = "semantic" if any(r.metrics.get("mode") == "semantic" for r in quote) else "mechanical"
    types_by_paper: dict[str, set] = {}
    for r in quote:
        if r.paper_id and r.claim_type:
            types_by_paper.setdefault(r.paper_id, set()).add(r.claim_type)
    coverage = _mean([len(t & set(COVERAGE_TYPES)) / len(COVERAGE_TYPES) for t in types_by_paper.values()])
    metrics = {
        "paper_relevance@k": _mean(rel),
        "citation_precision": supported / len(quote) if quote else None,
        "coverage_score": coverage,
        "hallucination_rate": (1 - locatable / len(quote)) if quote else None,
        "avg_cost": _mean([r.tokens for r in results]),
        "avg_latency": _mean([r.latency_s for r in results]),
        "avg_steps": _mean([r.steps for r in results]),
    }
    clusters: dict[str, dict] = {}
    for r in results:
        if not r.passed:
            ft = r.failure_type or "unknown"
            c = clusters.setdefault(ft, {"count": 0, "case_ids": []})
            c["count"] += 1
            c["case_ids"].append(r.case_id)
    category_counts = {c: sum(1 for r in results if r.category == c) for c in CATEGORIES}
    return {
        "metrics": metrics,
        "citation_mode": mode,
        "failure_clusters": clusters,
        "category_counts": category_counts,
        "total": len(results),
        "passed": sum(1 for r in results if r.passed),
    }


def validate_suite(cases: list[dict], agg: dict) -> list[str]:
    problems = []
    cats = {c["category"] for c in cases}
    for c in CATEGORIES:
        if c not in cats:
            problems.append(f"missing category {c}")
    if len(cases) < 20:
        problems.append(f"only {len(cases)} cases (<20)")
    for m in REQUIRED_METRICS:
        if agg["metrics"].get(m) is None:
            problems.append(f"missing metric {m}")
    return problems


def run_eval(cases: list[dict], ctx: EvalContext) -> tuple[dict, bool]:
    results = [run_case(c, ctx) for c in cases]
    agg = aggregate(results)
    problems = validate_suite(cases, agg)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    report = {
        "version": __version__,
        "timestamp": ts,
        "total": agg["total"],
        "passed": agg["passed"],
        "citation_mode": agg["citation_mode"],
        "metrics": agg["metrics"],
        "category_counts": agg["category_counts"],
        "failure_clusters": agg["failure_clusters"],
        "suite_problems": problems,
        "results": [asdict(r) for r in results],
    }
    passed = all(r.passed for r in results) and not problems
    return report, passed


def render_summary(report: dict) -> str:
    m = report["metrics"]
    lines = [
        f"# 评测摘要（eval_summary） v{report['version']}",
        "",
        f"- 用例总数：{report['total']}，通过：{report['passed']}",
        f"- 引用判分口径：**{report['citation_mode']}**（semantic=LLM 语义判定；mechanical=机械可定位下界，无 Key 降级）",
        "",
        "## 七指标",
        "",
        "| 指标 | 值 |",
        "|:---|:---|",
    ]
    for key in REQUIRED_METRICS:
        val = m.get(key)
        lines.append(f"| {key} | {val if val is None else round(val, 4)} |")
    lines += ["", "## 五类用例分布", "", "| 类别 | 条数 |", "|:---|:---|"]
    for c in CATEGORIES:
        lines.append(f"| {c} | {report['category_counts'].get(c, 0)} |")
    lines += ["", "## 失败聚类", ""]
    clusters = report.get("failure_clusters") or {}
    if not clusters:
        lines.append("无失败用例。")
    else:
        lines += ["| 失败类型 | 次数 | 代表 case |", "|:---|:---|:---|"]
        for ft, c in sorted(clusters.items(), key=lambda kv: -kv[1]["count"]):
            lines.append(f"| {ft} | {c['count']} | {', '.join(c['case_ids'][:5])} |")
    lines += ["", "## 改进项", ""]
    if clusters:
        top = max(clusters.items(), key=lambda kv: kv[1]["count"])
        lines.append(f"- 优先修复最高频失败模式 `{top[0]}`（{top[1]['count']} 次），而非最新出现的个例（§8.3.3）。")
    else:
        lines.append("- 当前全集通过；持续扩充边界/失败类用例以暴露新失败模式。")
    if report.get("suite_problems"):
        lines += ["", "## 套件门禁问题", ""] + [f"- {p}" for p in report["suite_problems"]]
    lines.append("")
    return "\n".join(lines)