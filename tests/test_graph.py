"""Graph contract: four roles on LangGraph, outputs, rewrite cap, budget, honest partial failure."""

import json
import time

import httpx

from helpers import make_client
from pdf_helpers import make_pdf

from paper_agent.agents.reviewer import ReviewResult
from paper_agent.config import load_limits, load_llm_config
from paper_agent.graph import run_survey
from paper_agent.tools.download import PdfDownloader
from paper_agent.tools.schemas import Paper, SearchResult, Verdict

PAGES = [
    ["1 Introduction", "We propose a graph-based retrieval framework for scientific review."],
    ["4 Experiments", "We evaluate on two benchmark datasets."],
]


def make_paper(pid, year=2025):
    bare = pid.split(":")[1]
    return Paper(
        paper_id=pid, title=f"Paper {bare}", year=year,
        abs_url=f"https://arxiv.org/abs/{bare}", pdf_url=f"https://arxiv.org/pdf/{bare}",
    )


class StubSearcher:
    def __init__(self, papers):
        self.papers = papers
        self.called = False

    def search(self, query, max_results=None):
        self.called = True
        papers = self.papers[:max_results] if max_results else self.papers
        return SearchResult(query=query, papers=papers)


class StubReviewer:
    """Flags the claim at a given index of the active list per round."""

    def __init__(self, flags_by_round):
        self.flags_by_round = flags_by_round
        self.rounds = []

    def review(self, claims, parsed_map, round=0):
        self.rounds.append(round)
        idx = self.flags_by_round.get(round)
        verdicts = []
        for i, c in enumerate(claims):
            if idx is not None and i == idx:
                verdicts.append(Verdict(
                    claim_id=c.claim_id, verdict="unsupported", reason="stub flag",
                    action="revise", reviewer="stub", semantic_checked=True, round=round,
                ))
            else:
                verdicts.append(Verdict(
                    claim_id=c.claim_id, verdict="supported", reason="ok",
                    action="pass", reviewer="stub", semantic_checked=True, round=round,
                ))
        return ReviewResult(verdicts=verdicts)


def make_downloader(tmp_path, handler=None):
    content = make_pdf(tmp_path / "src.pdf", PAGES).read_bytes()
    handler = handler or (lambda r: httpx.Response(200, content=content))
    return PdfDownloader(
        limits=load_limits(env={}), client=make_client(handler), cache_root=tmp_path / "cache",
    )


def run(tmp_path, papers, reviewer=None, limits=None, monotonic=None, downloader=None, override=None):
    return run_survey(
        "graph rag",
        out_root=tmp_path / "out",
        limits=limits or load_limits(env={}),
        searcher=StubSearcher(papers),
        downloader=downloader or make_downloader(tmp_path),
        llm_config=load_llm_config(env={}),  # no key: rules-only + mechanical reviewer
        db_path=tmp_path / "ev.sqlite",
        reviewer=reviewer,
        monotonic=monotonic or time.monotonic,
        papers_override=override,
    )


def test_outputs_roles_and_trace(tmp_path):
    papers = [make_paper("arxiv:2502.01113"), make_paper("arxiv:2410.20724", 2024)]
    res = run(tmp_path, papers)
    assert res.error is None
    for name in ["review.md", "comparison.csv", "papers.bib", "evidence.jsonl",
                 "papers.jsonl", "review_report.jsonl", "trace.jsonl"]:
        assert (res.out_dir / name).exists(), name
    assert len(res.claims) >= 2
    assert all(v.action == "pass" for v in res.verdicts)
    assert res.rewrite_rounds == 0
    trace = [json.loads(l) for l in (res.out_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
    roles = {e.get("role") for e in trace if e.get("role")}
    assert {"searcher", "reader", "synthesizer", "reviewer"} <= roles
    assert res.steps >= 4


def test_rewrite_loop_demotes_flagged(tmp_path):
    papers = [make_paper("arxiv:2502.01113")]
    rev = StubReviewer({0: 0})  # flag first claim in round 0 only
    res = run(tmp_path, papers, reviewer=rev)
    assert res.rewrite_rounds == 1
    assert len(res.demoted) == 1
    review = (res.out_dir / "review.md").read_text(encoding="utf-8")
    assert "证据不足" in review
    assert rev.rounds == [0, 1]


def test_rewrite_cap_forced_demotion(tmp_path):
    papers = [make_paper("arxiv:2502.01113"), make_paper("arxiv:2410.20724", 2024)]
    rev = StubReviewer({0: 0, 1: 0, 2: 0})  # keeps flagging new first claim every round
    res = run(tmp_path, papers, reviewer=rev)
    assert res.rewrite_rounds == 2  # hard cap, no infinite loop
    assert len(res.demoted) == 3
    assert rev.rounds == [0, 1, 2]


def test_budget_truncation_noted(tmp_path):
    papers = [make_paper("arxiv:2502.01113"), make_paper("arxiv:2410.20724", 2024)]

    class JumpClock:
        def __init__(self):
            self.t = 0.0

        def __call__(self):
            self.t += 400.0  # each check jumps 400s; budget 900s exhausted quickly
            return self.t

    res = run(tmp_path, papers, monotonic=JumpClock())
    assert res.truncated is True
    review = (res.out_dir / "review.md").read_text(encoding="utf-8")
    assert "预算" in review  # truncation position disclosed


def test_partial_download_failure_honest(tmp_path):
    papers = [make_paper("arxiv:2502.01113"), make_paper("arxiv:2410.20724", 2024)]
    content = make_pdf(tmp_path / "src.pdf", PAGES).read_bytes()

    def handler(request):
        if "2410.20724" in str(request.url):
            return httpx.Response(404)
        return httpx.Response(200, content=content)

    res = run(tmp_path, papers, downloader=make_downloader(tmp_path, handler))
    assert res.error is None  # run continues with the readable paper
    assert "arxiv:2410.20724" in res.paper_errors
    assert all(c.paper_id == "arxiv:2502.01113" for c in res.claims)


def test_papers_override_skips_search(tmp_path):
    papers = [make_paper("arxiv:2502.01113")]
    searcher = StubSearcher([])
    res = run_survey(
        "graph rag",
        out_root=tmp_path / "out",
        limits=load_limits(env={}),
        searcher=searcher,
        downloader=make_downloader(tmp_path),
        llm_config=load_llm_config(env={}),
        db_path=tmp_path / "ev.sqlite",
        papers_override=papers,
    )
    assert searcher.called is False
    assert len(res.papers) == 1