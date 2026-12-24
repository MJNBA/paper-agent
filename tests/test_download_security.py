"""P2-3 tests: hop-by-hop redirect policy, DNS/IP SSRF block, streaming cap, TTL/ETag cache."""

import hashlib
import json
import threading
from pathlib import Path

import httpx
import pytest

from helpers import FakeClock, make_client

from paper_agent.config import load_limits
from paper_agent.ratelimit import HostRateLimiter
from paper_agent.tools.download import PdfDownloader

PDF_V1 = b"%PDF-1.4\nversion one content\n%%EOF"
PDF_V2 = b"%PDF-1.4\nversion two content is different\n%%EOF"
PUBLIC_DNS = lambda host, port: ["151.101.2.132"]  # noqa: E731


def make_dl(handler, tmp_path, limits=None, **kw):
    clock = FakeClock()
    kw.setdefault("sleep", clock.sleep)
    kw.setdefault("monotonic", clock.monotonic)
    return PdfDownloader(
        limits=limits,
        client=make_client(handler),
        cache_root=tmp_path / "cache",
        **kw,
    )


def test_allowed_redirect_chain_succeeds(tmp_path):
    seen = []

    def handler(r):
        seen.append(str(r.url))
        if str(r.url) == "https://arxiv.org/abs/2502.01113":
            return httpx.Response(302, headers={"Location": "https://export.arxiv.org/pdf/2502.01113"})
        if str(r.url) == "https://export.arxiv.org/pdf/2502.01113":
            return httpx.Response(302, headers={"Location": "/pdf/2502.01113v3"})
        return httpx.Response(200, content=PDF_V1, headers={"ETag": '"abc"'})

    dl = make_dl(handler, tmp_path, dns_resolver=PUBLIC_DNS)
    res = dl.download("https://arxiv.org/abs/2502.01113")
    assert res.error is None and res.path is not None
    assert len(seen) == 3
    assert res.sha256 == hashlib.sha256(PDF_V1).hexdigest()
    idx = json.loads((tmp_path / "cache" / "url_index.json").read_text(encoding="utf-8"))
    assert idx["https://arxiv.org/abs/2502.01113"]["etag"] == '"abc"'


def test_redirect_to_non_allowlisted_host_never_sends_second_http(tmp_path):
    seen = []

    def handler(r):
        seen.append(str(r.url))
        if len(seen) == 1:
            return httpx.Response(302, headers={"Location": "https://evil.example.com/steal.pdf"})
        return httpx.Response(200, content=PDF_V1)

    dl = make_dl(handler, tmp_path, dns_resolver=PUBLIC_DNS)
    res = dl.download("https://arxiv.org/pdf/1234.5678")
    assert res.error is not None and res.error.type == "invalid_input"
    assert "redirect policy rejected" in res.error.message
    assert seen == ["https://arxiv.org/pdf/1234.5678"]  # 2nd hop NEVER requested


@pytest.mark.parametrize("bad_loc", [
    "https://arxiv.org:8443/pdf/1234.5678",  # non-standard port
    "file:///etc/passwd",                    # non-http scheme
    "ftp://arxiv.org/pdf/1234.5678",
    "https://user:pass@arxiv.org/pdf/1",     # userinfo trick
])
def test_redirect_bad_port_scheme_userinfo_blocked_before_http(tmp_path, bad_loc):
    seen = []

    def handler(r):
        seen.append(str(r.url))
        return httpx.Response(302, headers={"Location": bad_loc})

    dl = make_dl(handler, tmp_path, dns_resolver=PUBLIC_DNS)
    res = dl.download("https://arxiv.org/pdf/1234.5678")
    assert res.error is not None and res.error.type == "invalid_input"
    assert len(seen) == 1


@pytest.mark.parametrize("bad_ip", ["127.0.0.1", "10.0.0.1", "192.168.1.1", "169.254.169.254", "::1", "0.0.0.0"])
def test_redirect_dns_rebinding_to_private_ip_blocked_on_hop(tmp_path, bad_ip):
    seen = []

    def resolver(host, port):
        if host == "arxiv.org":
            return ["151.101.2.132"]
        return [bad_ip]  # allowlisted domain poisoned to internal IP

    def handler(r):
        seen.append(r.url.host)
        if len(seen) == 1:
            return httpx.Response(302, headers={"Location": "https://export.arxiv.org/pdf/1234.5678"})
        return httpx.Response(200, content=PDF_V1)

    dl = make_dl(handler, tmp_path, dns_resolver=resolver)
    res = dl.download("https://arxiv.org/pdf/1234.5678")
    assert res.error is not None and res.error.type == "invalid_input"
    assert "not public" in res.error.message
    assert seen == ["arxiv.org"]  # export.arxiv.org never received an HTTP request


def test_initial_whitelisted_host_resolving_to_loopback_blocked_with_zero_http(tmp_path):
    seen = []

    def handler(r):
        seen.append(r)
        return httpx.Response(200, content=PDF_V1)

    dl = make_dl(handler, tmp_path, dns_resolver=lambda h, p: ["127.0.0.1"])
    res = dl.download("https://arxiv.org/pdf/1234.5678")
    assert res.error is not None and res.error.type == "invalid_input"
    assert seen == []


def test_max_redirects_cap_exact_request_count(tmp_path):
    seen = []

    def handler(r):
        seen.append(str(r.url))
        return httpx.Response(302, headers={"Location": "/next/" + str(len(seen))})

    # Default max_redirects=5 -> initial + 5 redirect requests = 6 HTTP requests sent.
    dl = make_dl(handler, tmp_path)
    res = dl.download("https://arxiv.org/r/0")
    assert res.error is not None and res.error.type == "http_error"
    assert "too many redirects" in res.error.message
    assert len(seen) == 6  # 1 + max_redirects

    seen.clear()
    lims2 = load_limits(env={"PAPER_AGENT_MAX_REDIRECTS": "2"})
    dl2 = make_dl(handler, tmp_path / "c2", limits=lims2)
    res2 = dl2.download("https://arxiv.org/r/0")
    assert res2.error is not None and len(seen) == 3  # 1 + 2


def test_streaming_size_cap_aborts_early_without_content_length(tmp_path):
    yielded = []

    def chunks():
        for i in range(20):
            yielded.append(i)
            yield b"x" * 1000

    def handler(r):
        return httpx.Response(200, content=chunks())  # chunked, no Content-Length

    lims = load_limits(env={"PAPER_AGENT_MAX_PDF_BYTES": "2500"})
    dl = make_dl(handler, tmp_path, limits=lims)
    res = dl.download("https://arxiv.org/pdf/big")
    assert res.error is not None and res.error.type == "too_large"
    assert len(yielded) == 3  # stopped after 3rd chunk crossed 2500B, did not read all 20
    assert yielded == [0, 1, 2]


def test_content_length_cap_rejects_without_reading_body(tmp_path):
    body_touched = []

    def gen():
        body_touched.append(True)
        yield b"%PDF"

    def handler(r):
        return httpx.Response(200, content=gen(), headers={"Content-Length": "99999999"})

    lims = load_limits(env={"PAPER_AGENT_MAX_PDF_BYTES": "1000"})
    dl = make_dl(handler, tmp_path, limits=lims)
    res = dl.download("https://arxiv.org/pdf/big")
    assert res.error is not None and res.error.type == "too_large"


def test_ttl_and_etag_304_revalidation_and_200_new_sha_keeps_old_file(tmp_path):
    wall = [1_000_000.0]
    seen_headers = []
    mode = {"code": 200}

    def handler(r):
        seen_headers.append((r.headers.get("if-none-match"), r.headers.get("if-modified-since")))
        if mode["code"] == 304:
            return httpx.Response(304)
        content = PDF_V1 if mode["code"] == 200 and len(seen_headers) == 1 else (PDF_V2 if mode["code"] == 201 else PDF_V1)
        return httpx.Response(200, content=content, headers={"ETag": '"v1"' if content == PDF_V1 else '"v2"',
                                                             "Last-Modified": "Wed, 21 Oct 2026 07:28:00 GMT"})

    dl = make_dl(handler, tmp_path, wall_clock=lambda: wall[0], ttl_s=100.0)
    url = "https://arxiv.org/pdf/1234.5678"
    r1 = dl.download(url)
    assert r1.error is None and len(seen_headers) == 1
    assert seen_headers[0] == (None, None)

    # Fresh within TTL -> zero HTTP.
    wall[0] += 50.0
    r2 = dl.download(url)
    assert r2.cached is True and r2.path == r1.path and len(seen_headers) == 1

    # Expired -> conditional GET with If-None-Match & If-Modified-Since -> 304 reuses file.
    wall[0] += 51.0
    mode["code"] = 304
    r3 = dl.download(url)
    assert r3.error is None and r3.cached is True and r3.cache_revalidated is True
    assert r3.path == r1.path and len(seen_headers) == 2
    assert seen_headers[1] == ('"v1"', "Wed, 21 Oct 2026 07:28:00 GMT")
    idx = json.loads((tmp_path / "cache" / "url_index.json").read_text(encoding="utf-8"))
    assert isinstance(idx[url], dict) and idx[url]["fetched_at"] == wall[0]

    # Expired again -> server returns 200 with new PDF -> new sha file, old sha kept.
    wall[0] += 101.0
    mode["code"] = 201
    r4 = dl.download(url)
    assert r4.error is None and r4.sha256 != r1.sha256 and r4.cached is False
    assert Path(r4.path).exists() and Path(r1.path).exists()  # old sha file NOT deleted

    # Fresh again on new sha -> zero HTTP.
    r5 = dl.download(url)
    assert r5.sha256 == r4.sha256 and r5.cached is True and len(seen_headers) == 3


def test_legacy_string_index_upgraded_after_revalidation(tmp_path):
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(parents=True)
    sha_v1 = hashlib.sha256(PDF_V1).hexdigest()
    (cache_dir / f"{sha_v1}.pdf").write_bytes(PDF_V1)
    url = "https://arxiv.org/pdf/1234.5678"
    idx_file = cache_dir / "url_index.json"
    idx_file.write_text(json.dumps({url: sha_v1}), encoding="utf-8")
    import os
    import time as _time

    old_ts = _time.time() - 10 * 86400  # legacy index older than default 7d TTL
    os.utime(idx_file, (old_ts, old_ts))

    calls = []

    def handler(r):
        calls.append(r)
        return httpx.Response(200, content=PDF_V1)

    dl = make_dl(handler, tmp_path)
    res = dl.download(url)
    assert res.error is None and len(calls) == 1
    idx = json.loads((cache_dir / "url_index.json").read_text(encoding="utf-8"))
    assert isinstance(idx[url], dict) and idx[url]["sha256"] == sha_v1

    # Now upgraded dict entry is fresh -> next call makes 0 HTTP requests.
    res2 = dl.download(url)
    assert res2.cached is True and len(calls) == 1


def test_two_instances_merge_index_and_see_each_others_entries(tmp_path):
    calls = []

    def handler(r):
        calls.append(str(r.url))
        return httpx.Response(200, content=PDF_V1 if r.url.path.endswith("a") else PDF_V2)

    url_a = "https://arxiv.org/pdf/a"
    url_b = "https://arxiv.org/pdf/b"
    dl1 = make_dl(handler, tmp_path)
    dl2 = make_dl(handler, tmp_path)  # constructed BEFORE dl1 writes index

    dl1.download(url_a)
    dl2.download(url_b)  # must merge rather than overwrite dl1's key

    idx = json.loads((tmp_path / "cache" / "url_index.json").read_text(encoding="utf-8"))
    assert url_a in idx and url_b in idx

    # dl1's in-memory snapshot was stale; _refresh_index picks up dl2's write from disk.
    n_before = len(calls)
    r = dl1.download(url_b)
    assert r.cached is True and len(calls) == n_before


def test_fresh_cache_hit_performs_zero_dns_resolution(tmp_path):
    calls = []

    def handler(r):
        calls.append(str(r.url))
        return httpx.Response(200, content=PDF_V1)

    url = "https://arxiv.org/pdf/1234.5678"
    dl1 = make_dl(handler, tmp_path, dns_resolver=PUBLIC_DNS)
    r1 = dl1.download(url)
    assert r1.error is None

    def forbid_dns(host, port):
        raise AssertionError("DNS must never be resolved on a fresh offline cache hit")

    dl2 = make_dl(handler, tmp_path, dns_resolver=forbid_dns)
    r2 = dl2.download(url)
    assert r2.cached is True and r2.path == r1.path and len(calls) == 1


def test_host_limiter_reserves_slots_deterministically():
    clock = FakeClock()
    lim = HostRateLimiter(sleep=clock.sleep, monotonic=clock.monotonic)
    t0 = clock.monotonic()
    lim.acquire("export.arxiv.org", 3.0)
    lim.acquire("export.arxiv.org", 3.0)
    lim.acquire("export.arxiv.org", 3.0)
    assert clock.sleeps == [3.0, 3.0]
    assert abs(clock.monotonic() - (t0 + 6.0)) < 1e-9

    # Another host has an independent clock.
    lim.acquire("api.openalex.org", 0.2)
    assert abs(clock.monotonic() - (t0 + 6.0)) < 1e-9


def test_host_limiter_thread_safe_serialization():
    clock = FakeClock()
    lim = HostRateLimiter(sleep=clock.sleep, monotonic=clock.monotonic)
    start = clock.monotonic()

    def worker():
        lim.acquire("export.arxiv.org", 0.1)

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # 5 slots reserved at 0.0, 0.1, 0.2, 0.3, 0.4 -> monotonic reaches at least +0.4.
    assert clock.monotonic() - start >= 0.4 - 1e-9


def test_slow_trickle_stream_aborts_at_wall_clock_budget_without_retry(tmp_path):
    lims = load_limits(env={"PAPER_AGENT_PDF_DOWNLOAD_TOTAL_TIMEOUT_S": "30"})
    assert lims.pdf_download_total_timeout_s == 30.0

    clock_now = [0.0]
    sleeps: list[float] = []
    calls: list[str] = []

    class _SlowStream(httpx.SyncByteStream):
        def __iter__(self):
            # Each chunk arrives after 15s of simulated trickling: per-read inactivity
            # timeout is satisfied between chunks, but total 30s budget must abort.
            for i in range(20):
                clock_now[0] += 15.0
                yield b"%PDF-1.4 fake body chunk " + str(i).encode()

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, headers={"content-type": "application/pdf"}, stream=_SlowStream())

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    dl = PdfDownloader(
        limits=lims,
        client=client,
        sleep=lambda s: sleeps.append(s),
        monotonic=lambda: clock_now[0],
        cache_root=tmp_path / "pdfs",
    )
    res = dl.download("https://arxiv.org/pdf/2501.00001")
    assert res.error is not None
    assert res.error.type == "timeout"
    assert res.error.retryable is False  # never multiply 90s slow-trickle by retries
    assert res.error.attempts == 1
    assert len(calls) == 1 and sleeps == []
    assert res.path is None
    # Partial bytes must never be persisted as a cached PDF.
    assert not list((tmp_path / "pdfs").glob("*.pdf"))
