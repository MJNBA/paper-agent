"""Citation expansion contract: depth cap, total cap, cycle safety, honest truncation."""

import json

import httpx

from helpers import FakeClock, make_client

from paper_agent.config import load_limits
from paper_agent.tools.expand import CitationExpander
from paper_agent.tools.openalex import OpenAlexSearcher


def work(wid, refs=(), year=2024):
    return {
        "id": f"https://openalex.org/{wid}",
        "doi": None,
        "title": f"Work {wid}",
        "publication_year": year,
        "cited_by_count": 1,
        "authorships": [],
        "abstract_inverted_index": None,
        "primary_location": {"landing_page_url": f"https://openalex.org/{wid}", "pdf_url": None},
        "best_oa_location": None,
        "referenced_works": [f"https://openalex.org/{r}" for r in refs],
        "cited_by_api_url": f"https://api.openalex.org/works?filter=cites:{wid}",
    }


GRAPH = {
    "W1": work("W1", refs=["W2", "W3"]),
    "W2": work("W2", refs=["W4"]),
    "W3": work("W3", refs=["W1"]),  # cycle back to seed
    "W4": work("W4", refs=[]),
}


def handler(request):
    from urllib.parse import unquote
    url = unquote(str(request.url))
    if "filter=cites:" in url:
        return httpx.Response(200, content=json.dumps({"results": []}).encode())
    if "filter=ids.openalex:" in url:
        ids = url.split("filter=ids.openalex:")[1].split("&")[0].split("|")
        return httpx.Response(200, content=json.dumps({"results": [GRAPH[i] for i in ids if i in GRAPH]}).encode())
    for wid, w in GRAPH.items():
        if url.rstrip("/").endswith(f"/works/{wid}"):
            return httpx.Response(200, content=json.dumps(w).encode())
    return httpx.Response(404)


def make_expander(limits=None):
    clock = FakeClock()
    s = OpenAlexSearcher(
        limits=limits or load_limits(env={}),
        client=make_client(handler),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )
    return CitationExpander(searcher=s, limits=limits or load_limits(env={}))


def test_depth_one_references_only():
    res = make_expander().expand("openalex:W1", depth=1)
    assert res.error is None
    ids = {p.paper_id for p in res.papers}
    assert ids == {"openalex:W2", "openalex:W3"}


def test_depth_two_and_cycle_safe():
    res = make_expander().expand("openalex:W1", depth=2)
    ids = {p.paper_id for p in res.papers}
    assert "openalex:W4" in ids
    assert "openalex:W1" not in ids  # seed never re-added; cycle terminated


def test_depth_capped_by_config():
    limits = load_limits(env={"PAPER_AGENT_CITATION_EXPAND_DEPTH": "1"})
    res = make_expander(limits).expand("openalex:W1", depth=5)  # requested 5, capped to 1
    ids = {p.paper_id for p in res.papers}
    assert "openalex:W4" not in ids


def test_total_cap_truncation_flag():
    limits = load_limits(env={"PAPER_AGENT_MAX_CANDIDATES": "2"})
    res = make_expander(limits).expand("openalex:W1", depth=2)
    assert len(res.papers) <= 2
    assert res.truncated is True