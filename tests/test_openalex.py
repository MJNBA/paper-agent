"""OpenAlex search contract: mapping, inverted-index abstract, polite pool, failures."""

import json

import httpx

from helpers import FakeClock, make_client

from paper_agent.config import load_limits
from paper_agent.tools.openalex import OpenAlexSearcher

WORK_ARXIV = {
    "id": "https://openalex.org/W4400000001",
    "doi": "https://doi.org/10.48550/arXiv.2502.01113",
    "title": "GFM-RAG: Graph Foundation Model for Retrieval Augmented Generation",
    "publication_year": 2025,
    "cited_by_count": 42,
    "authorships": [
        {"author": {"display_name": "Alice Zhang"}},
        {"author": {"display_name": "Bob Li"}},
    ],
    "abstract_inverted_index": {
        "Graph": [0], "retrieval": [1], "augmented": [2], "generation": [3], "rocks": [4]
    },
    "primary_location": {"landing_page_url": "https://arxiv.org/abs/2502.01113", "pdf_url": None},
    "best_oa_location": {"pdf_url": "https://arxiv.org/pdf/2502.01113"},
    "referenced_works": ["https://openalex.org/W2", "https://openalex.org/W3"],
    "cited_by_api_url": "https://api.openalex.org/works?filter=cites:W4400000001",
}
WORK_OTHER = {
    "id": "https://openalex.org/W4400000002",
    "doi": "https://doi.org/10.1234/xyz.2024.001",
    "title": "A Survey of Evidence Grounded Review",
    "publication_year": 2024,
    "cited_by_count": 7,
    "authorships": [{"author": {"display_name": "Carol Wu"}}],
    "abstract_inverted_index": None,
    "primary_location": {"landing_page_url": "https://doi.org/10.1234/xyz.2024.001", "pdf_url": None},
    "best_oa_location": None,
    "referenced_works": [],
    "cited_by_api_url": "https://api.openalex.org/works?filter=cites:W4400000002",
}


def payload(results):
    return json.dumps({"meta": {"count": len(results)}, "results": results}).encode()


def ok_handler(request):
    return httpx.Response(200, content=payload([WORK_ARXIV, WORK_OTHER]))


def make_searcher(handler, clock=None, mailto=None):
    clock = clock or FakeClock()
    return OpenAlexSearcher(
        limits=load_limits(env={}),
        client=make_client(handler),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        mailto=mailto,
    ), clock


def test_mapping_and_abstract_reconstruction():
    s, _ = make_searcher(ok_handler)
    res = s.search("graph rag", max_results=5)
    assert res.error is None
    assert len(res.papers) == 2
    p = res.papers[0]
    assert p.paper_id == "arxiv:2502.01113"  # arXiv id recognized from DOI
    assert p.source == "openalex"
    assert p.year == 2025
    assert p.authors == ["Alice Zhang", "Bob Li"]
    assert p.abstract == "Graph retrieval augmented generation rocks"
    assert p.abs_url == "https://arxiv.org/abs/2502.01113"
    assert p.pdf_url == "https://arxiv.org/pdf/2502.01113"
    assert p.doi == "10.48550/arXiv.2502.01113"
    assert p.cited_by_count == 42
    q = res.papers[1]
    assert q.paper_id == "openalex:W4400000002"
    assert q.abstract == ""  # missing abstract stays empty, never fabricated
    assert q.pdf_url is None


def test_empty_query_invalid_input_no_request():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, content=payload([]))

    s, _ = make_searcher(handler)
    res = s.search("   ")
    assert res.error is not None
    assert res.error.type == "invalid_input"
    assert calls == []


def test_empty_result_structured():
    s, _ = make_searcher(lambda r: httpx.Response(200, content=payload([])))
    res = s.search("no such topic xyz")
    assert res.error is not None
    assert res.error.type == "empty_result"


def test_rate_limit_retry_then_success():
    state = {"n": 0}

    def handler(request):
        state["n"] += 1
        if state["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(200, content=payload([WORK_ARXIV]))

    s, clock = make_searcher(handler)
    res = s.search("graph rag")
    assert res.error is None
    assert res.attempts == 2
    assert any(d >= 1.0 for d in clock.sleeps)


def test_polite_pool_mailto_param():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        return httpx.Response(200, content=payload([WORK_ARXIV]))

    s, _ = make_searcher(handler, mailto="dev@example.com")
    s.search("graph rag")
    from urllib.parse import unquote
    assert "mailto=dev@example.com" in unquote(seen["url"])


def test_request_interval_between_calls():
    s, clock = make_searcher(ok_handler)
    s.search("graph rag")
    s.search("graph rag again")
    assert any(0 < d <= 0.2 + 1e-9 for d in clock.sleeps)