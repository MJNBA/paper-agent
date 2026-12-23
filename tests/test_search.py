"""search_papers contract: success, dedup, and structured failure paths (manual 7.4)."""

import httpx

from helpers import FakeClock, make_client

from paper_agent.tools.search import ArxivSearcher, build_search_query


def make_searcher(handler, clock=None, limits=None):
    clock = clock or FakeClock()
    searcher = ArxivSearcher(
        limits=limits,
        client=make_client(handler),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )
    return searcher, clock


def test_success_parses_and_dedups(sample_atom):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, text=sample_atom)

    s, _ = make_searcher(handler)
    res = s.search("graph retrieval augmented generation")
    assert res.error is None
    assert len(res.papers) == 2  # 3 entries, duplicate arxiv id removed
    p = res.papers[0]
    assert p.paper_id == "arxiv:2501.14050"
    assert p.version == "v2"
    assert p.year == 2025
    assert p.abs_url == "https://arxiv.org/abs/2501.14050v2"
    assert p.pdf_url == "http://arxiv.org/pdf/2501.14050v2"
    assert p.authors == ["Alice Zhang", "Bob Li"]
    assert p.primary_category == "cs.CL"
    assert p.source == "arxiv"
    assert res.total_found == 3
    params = seen[0].url.params
    assert params["search_query"] == "all:graph AND all:retrieval AND all:augmented AND all:generation"
    assert params["max_results"] == "5"
    assert params["sortBy"] == "relevance"


def test_prefixed_query_passthrough(sample_atom):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, text=sample_atom)

    s, _ = make_searcher(handler)
    s.search('ti:"electron thermal conductivity"')
    assert seen[0].url.params["search_query"] == 'ti:"electron thermal conductivity"'


def test_build_search_query():
    assert build_search_query("graph rag") == "all:graph AND all:rag"
    assert build_search_query("  cat:cs.CL  ") == "cat:cs.CL"
    assert build_search_query("all:electron") == "all:electron"


def test_empty_result_structured(empty_atom):
    s, _ = make_searcher(lambda r: httpx.Response(200, text=empty_atom))
    res = s.search("nonexistent topic xyzzy")
    assert res.papers == []
    assert res.error is not None
    assert res.error.type == "empty_result"
    assert res.total_found == 0


def test_rate_limit_retry_then_success(sample_atom):
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "5"}, text="slow down")
        return httpx.Response(200, text=sample_atom)

    s, clock = make_searcher(handler)
    res = s.search("graph rag")
    assert res.error is None
    assert len(calls) == 2
    assert res.attempts == 2
    assert 5.0 in clock.sleeps  # Retry-After respected


def test_rate_limit_exhausted():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(503, text="busy")

    s, _ = make_searcher(handler)
    res = s.search("graph rag")
    assert res.error.type == "rate_limited"
    assert res.error.retryable is True
    assert len(calls) == 4  # 1 + max_retries(3)
    assert res.attempts == 4
    assert res.papers == []


def test_timeout_structured():
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ConnectTimeout("timed out")

    s, _ = make_searcher(handler)
    res = s.search("graph rag")
    assert res.error.type == "timeout"
    assert len(calls) == 4


def test_network_error_structured():
    def handler(request):
        raise httpx.ConnectError("connection reset")

    s, _ = make_searcher(handler)
    res = s.search("graph rag")
    assert res.error.type == "network"


def test_parse_error_structured():
    s, _ = make_searcher(lambda r: httpx.Response(200, text="this is <<< not xml"))
    res = s.search("graph rag")
    assert res.error.type == "parse_error"
    assert res.attempts == 1


def test_http_400_no_retry():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(400, text="start must be an integer")

    s, _ = make_searcher(handler)
    res = s.search("graph rag")
    assert res.error.type == "http_error"
    assert res.error.retryable is False
    assert len(calls) == 1


def test_invalid_input_no_request():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, text="<feed/>")

    s, _ = make_searcher(handler)
    res = s.search("   ")
    assert res.error.type == "invalid_input"
    assert calls == []


def test_request_interval_enforced(sample_atom):
    s, clock = make_searcher(lambda r: httpx.Response(200, text=sample_atom))
    s.search("graph rag")
    s.search("graph rag")
    assert 3.0 in clock.sleeps  # second call waits the official 3s interval


def test_max_results_override(sample_atom):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, text=sample_atom)

    s, _ = make_searcher(handler)
    s.search("graph rag", max_results=3)
    assert seen[0].url.params["max_results"] == "3"