"""Multi-source search contract: cross-source dedup, merge, deterministic ranking, partial failure."""

from paper_agent.config import load_limits
from paper_agent.tools.schemas import Paper, SearchResult, ToolError
from paper_agent.tools.search_multi import MultiSourceSearcher


def paper(pid, title, year, source="arxiv", **kw):
    base = dict(
        paper_id=pid, title=title, year=year,
        abs_url=f"https://arxiv.org/abs/{pid.split(':')[-1]}",
        source=source, sources=[source],
    )
    base.update(kw)
    return Paper(**base)


class StubSearcher:
    def __init__(self, result):
        self.result = result

    def search(self, query, max_results=None):
        return self.result


def ok(papers):
    return SearchResult(query="q", papers=papers)


def make_multi(arxiv_papers, openalex_papers, limits=None):
    return MultiSourceSearcher(
        arxiv=StubSearcher(ok(arxiv_papers)),
        openalex=StubSearcher(ok(openalex_papers)),
        limits=limits or load_limits(env={}),
    )


def test_dedup_by_arxiv_id_merges_sources():
    a = paper("arxiv:2502.01113", "GFM-RAG", 2025, pdf_url="https://arxiv.org/pdf/2502.01113")
    o = paper("arxiv:2502.01113", "GFM-RAG", 2025, source="openalex",
              cited_by_count=42, doi="10.48550/arXiv.2502.01113")
    other = paper("openalex:W2", "A Survey", 2024, source="openalex")
    res = make_multi([a], [o, other]).search("q")
    assert res.error is None
    assert len(res.papers) == 2
    merged = next(p for p in res.papers if p.paper_id == "arxiv:2502.01113")
    assert merged.source == "merged"
    assert set(merged.sources) == {"arxiv", "openalex"}
    assert merged.cited_by_count == 42
    assert merged.pdf_url == "https://arxiv.org/pdf/2502.01113"


def test_dedup_by_title_requires_same_year():
    a = paper("arxiv:2501.00001", "Graph RAG", 2025)
    same = paper("openalex:W9", "Graph RAG", 2025, source="openalex")
    diff_year = paper("openalex:W10", "Graph RAG", 2024, source="openalex")
    res = make_multi([a], [same, diff_year]).search("q")
    ids = {p.paper_id for p in res.papers}
    assert "openalex:W9" not in ids  # merged into arxiv id
    assert "openalex:W10" in ids  # different year kept separate
    assert len(res.papers) == 2


def test_ranking_deterministic_rank_then_citations():
    p1 = paper("arxiv:2501.00001", "First", 2025, cited_by_count=1)
    p2 = paper("arxiv:2501.00002", "Second", 2025, cited_by_count=100)
    p3 = paper("openalex:W3", "Third", 2024, source="openalex", cited_by_count=50)
    # arXiv ranks: p1 rank0, p2 rank1; OpenAlex rank0: p3
    res = make_multi([p1, p2], [p3]).search("q")
    # best source rank: p1=0, p3=0, p2=1; tie p1/p3 broken by citations desc
    assert [p.paper_id for p in res.papers] == ["openalex:W3", "arxiv:2501.00001", "arxiv:2501.00002"]


def test_max_results_cap():
    papers = [paper(f"arxiv:2501.0000{i}", f"P{i}", 2025) for i in range(1, 6)]
    res = make_multi(papers, []).search("q", max_results=2)
    assert len(res.papers) == 2


def test_partial_source_failure_keeps_other():
    arxiv = StubSearcher(SearchResult(query="q", error=ToolError(type="rate_limited", message="429")))
    multi = MultiSourceSearcher(
        arxiv=arxiv,
        openalex=StubSearcher(ok([paper("openalex:W2", "Survey", 2024, source="openalex")])),
        limits=load_limits(env={}),
    )
    res = multi.search("q")
    assert res.error is None
    assert len(res.papers) == 1
    assert res.source_errors["arxiv"].type == "rate_limited"


def test_both_sources_fail_structured_error():
    err = SearchResult(query="q", error=ToolError(type="network", message="down"))
    multi = MultiSourceSearcher(arxiv=StubSearcher(err), openalex=StubSearcher(err), limits=load_limits(env={}))
    res = multi.search("q")
    assert res.error is not None
    assert res.papers == []