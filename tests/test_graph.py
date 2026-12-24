"""Graph contract: four roles on LangGraph, outputs, rewrite cap, budget, honest partial failure."""

import json
import time

import httpx

from helpers import make_client
from pdf_helpers import make_pdf

from paper_agent import __version__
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


def _tool_calls(out_dir):
    lines = (out_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(x) for x in lines if x.strip() and json.loads(x).get("event") == "tool_call"]


def test_forced_demotion_final_outputs_and_comparison_active_only(tmp_path):
    """Demoted metrics must not pollute comparison.csv or context matching, and forced demotion
    must leave review.md/comparison.csv consistent with final active set."""
    from paper_agent.tools.synthesize import synthesize_review

    pages = [
        ["4 Experiments",
         "ModelA achieves 80% accuracy on HotpotQA multi-hop benchmark splits today.",
         "ModelB achieves 75% F1 on HotpotQA reasoning benchmark splits today.",
         "We propose a provenance graph index for scientific evidence tracking.",
         "Our method aggregates passage evidence with bounded beam search over graphs."],
    ]
    content = make_pdf(tmp_path / "src2.pdf", pages).read_bytes()
    dl = PdfDownloader(limits=load_limits(env={}),
                       client=make_client(lambda r: httpx.Response(200, content=content)),
                       cache_root=tmp_path / "cache2")
    # 4 active claims initially; reviewer flags index 0 every round, cap=2 -> forced demotion of 3rd flag.
    res = run_survey(
        "graph rag", out_root=tmp_path / "out", limits=load_limits(env={"PAPER_AGENT_REVIEWER_REWRITES": "2"}),
        reviewer=StubReviewer({0: 0, 1: 0, 2: 0}), downloader=dl,
        llm_config=load_llm_config(env={}), db_path=tmp_path / "ev.sqlite",
        papers_override=[make_paper("arxiv:2502.01113")],
    )
    assert res.filter_rounds == res.rewrite_rounds == 2
    assert len(res.demoted) == 3 and len(res.claims) == 1
    review_md = res.paths["review"].read_text(encoding="utf-8")
    expected = synthesize_review("graph rag", res.papers, res.claims, res.demoted)
    # Final render must reflect post-forced-demotion active set, not stale synthesizer pass.
    assert res.claims[0].claim_id in expected.conclusion_ids
    for dc in res.demoted:
        assert f"[{dc.claim_id}] {dc.text}" not in review_md.split("## 局限与开放问题")[0]
        assert dc.claim_id not in expected.conclusion_ids
    import csv
    rows = list(csv.DictReader(res.paths["comparison"].read_text(encoding="utf-8").splitlines()))
    assert len(rows) == len(res.claims)
    assert all(r["quote"] not in {d.evidence.quote for d in res.demoted} for r in rows)
    # Trace steps equal tool_call count and version string matches package __version__.
    assert len(_tool_calls(res.out_dir)) == res.steps
    run_start = [json.loads(x) for x in res.paths["trace"].read_text(encoding="utf-8").splitlines()
                 if '"run_start"' in x][0]
    assert run_start["agent"] == f"graph@v{__version__}"
    assert res.paths["rejected"].exists()
    assert res.tokens_used == res.extraction_tokens + res.review_tokens


def test_demoted_metric_does_not_make_active_metric_comparable(tmp_path):
    pages = [["4 Experiments",
              "ModelA achieves 80% accuracy on HotpotQA multi-hop reasoning evaluations today.",
              "ModelB achieves 75% F1 on HotpotQA multi-hop reasoning evaluations today."]]
    content = make_pdf(tmp_path / "src3.pdf", pages).read_bytes()
    dl = PdfDownloader(limits=load_limits(env={}),
                       client=make_client(lambda r: httpx.Response(200, content=content)),
                       cache_root=tmp_path / "cache3")
    # Round 0 flags index 1 (second metric). With 2 metrics on HotpotQA both would be comparable if mixed;
    # after demotion only 1 active metric remains -> not_comparable.
    res = run_survey(
        "metrics", out_root=tmp_path / "out", limits=load_limits(env={}),
        reviewer=StubReviewer({0: 1}), downloader=dl,
        llm_config=load_llm_config(env={}), db_path=tmp_path / "ev.sqlite",
        papers_override=[make_paper("arxiv:2502.01113")],
    )
    import csv
    rows = list(csv.DictReader(res.paths["comparison"].read_text(encoding="utf-8").splitlines()))
    assert len(rows) == 1 and len(res.demoted) == 1
    assert rows[0]["comparability"] == "not_comparable"


def test_token_split_alias_rejected_persistence_and_source_errors(tmp_path):
    from paper_agent.agents.reader import ReadOutcome
    from paper_agent.tools.schemas import Claim, ClaimCandidate, ClaimEvidence, RejectedClaim, ToolError

    p = make_paper("arxiv:2502.01113")
    c1 = Claim(claim_id="c-keep-1", paper_id=p.paper_id, claim_type="contribution",
               text="We propose an evidence graph.",
               evidence=ClaimEvidence(url=p.abs_url, page=1, quote="We propose an evidence graph."),
               confidence="high", extracted_by="test")
    c2 = Claim(claim_id="c-flag-1", paper_id=p.paper_id, claim_type="method",
               text="Our method uses beam search.",
               evidence=ClaimEvidence(url=p.abs_url, page=1, quote="Our method uses beam search."),
               confidence="medium", extracted_by="test")
    cand = ClaimCandidate(paper_id=p.paper_id, claim_type="method", text="x", quote="short",
                          page=1, provenance="rule", url=p.abs_url)
    rej = RejectedClaim(candidate=cand, reason="quote too short")

    class FakeReader:
        def read(self, paper, trace=None):
            t0 = time.perf_counter()
            if trace:
                trace("reader_stub", {"paper_id": paper.paper_id}, t0, 1, role="reader")
            from paper_agent.tools.parse import ParseResult
            return ReadOutcome(claims=[c1, c2], parsed=None, error=None,
                               llm_usage={"total_tokens": 100}, rejected=[rej])

    class TokenReviewer:
        def __init__(self):
            self.rounds = []

        def review(self, claims, parsed_map, round=0):
            self.rounds.append(round)
            vs = []
            for c in claims:
                bad = c.claim_id == "c-flag-1"
                vs.append(Verdict(claim_id=c.claim_id, verdict="unsupported" if bad else "supported",
                                  reason="x", action="revise" if bad else "pass",
                                  reviewer="stub", semantic_checked=True, round=round))
            return ReviewResult(verdicts=vs, llm_usage={"total_tokens": 40}, llm_attempts=1)

    class PartialSearcher:
        def search(self, query, max_results=None):
            return SearchResult(query=query, papers=[p], source_errors={
                "openalex": ToolError(type="timeout", message="slow")})

    rev = TokenReviewer()
    res = run_survey(
        "q", out_root=tmp_path / "out", limits=load_limits(env={}),
        searcher=PartialSearcher(), reader=FakeReader(), reviewer=rev,
        llm_config=load_llm_config(env={}), db_path=tmp_path / "ev.sqlite",
    )
    assert res.extraction_tokens == 100 and res.review_tokens == 80 and res.tokens_used == 180
    assert res.filter_rounds == res.rewrite_rounds == 1
    assert res.claims == [c1] and res.demoted == [c2]
    assert res.source_errors == {"openalex": "timeout"}
    assert "openalex" in res.paths["review"].read_text(encoding="utf-8")
    rejected_lines = res.paths["rejected"].read_text(encoding="utf-8").splitlines()
    assert len(rejected_lines) == 1 and json.loads(rejected_lines[0])["reason"] == "quote too short"
    assert len(_tool_calls(res.out_dir)) == res.steps


def test_reviewer_budget_guard_skips_llm_call(tmp_path):
    class FakeClock:
        def __init__(self, vals):
            self.vals = vals
            self.i = 0

        def __call__(self):
            v = self.vals[min(self.i, len(self.vals) - 1)]
            self.i += 1
            return v

    rev = StubReviewer({})
    # calls: 1 start=0, 2 reader_start=0, 3 reader_loop=0, 4 reviewer_budget=100 (> run_budget_s=5)
    clock = FakeClock([0.0, 0.0, 0.0, 100.0, 100.0, 100.0])
    res = run_survey(
        "q", out_root=tmp_path / "out",
        limits=load_limits(env={"PAPER_AGENT_RUN_BUDGET_S": "5"}),
        reviewer=rev, downloader=make_downloader(tmp_path),
        llm_config=load_llm_config(env={}), db_path=tmp_path / "ev.sqlite",
        papers_override=[make_paper("arxiv:2502.01113")], monotonic=clock,
    )
    assert res.truncated is True
    assert rev.rounds == []  # reviewer never issued an LLM call over budget
    events = [json.loads(x) for x in res.paths["trace"].read_text(encoding="utf-8").splitlines()]
    assert any(e.get("event") == "budget_truncated" and e.get("where") == "reviewer" for e in events)