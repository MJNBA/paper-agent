"""download_pdf contract: public-only, hash, paywall refusal, structured failures."""

import hashlib
from pathlib import Path

import httpx

from helpers import FakeClock, make_client

from paper_agent.tools.download import PdfDownloader

PDF_BYTES = b"%PDF-1.4\nfake pdf content for tests\n%%EOF"


def make_dl(handler, tmp_path, limits=None):
    clock = FakeClock()
    dl = PdfDownloader(
        limits=limits,
        client=make_client(handler),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        cache_root=tmp_path / "cache",
    )
    return dl, clock


def test_download_success_and_hash(tmp_path):
    dl, _ = make_dl(
        lambda r: httpx.Response(200, content=PDF_BYTES, headers={"Content-Type": "application/pdf"}),
        tmp_path,
    )
    res = dl.download("https://arxiv.org/pdf/2502.01113v3")
    assert res.error is None
    assert res.sha256 == hashlib.sha256(PDF_BYTES).hexdigest()
    assert res.path.endswith(res.sha256 + ".pdf")
    assert Path(res.path).read_bytes() == PDF_BYTES
    assert res.size_bytes == len(PDF_BYTES)


def test_paywall_refused(tmp_path):
    dl, _ = make_dl(lambda r: httpx.Response(403, text="forbidden"), tmp_path)
    res = dl.download("https://arxiv.org/pdf/1234.5678")
    assert res.error.type == "paywall"
    assert res.error.retryable is False
    assert res.path is None


def test_host_not_allowed(tmp_path):
    calls = []

    def handler(r):
        calls.append(r)
        return httpx.Response(200, content=PDF_BYTES)

    dl, _ = make_dl(handler, tmp_path)
    res = dl.download("https://evil.example.com/paper.pdf")
    assert res.error.type == "invalid_input"
    assert calls == []  # refused before any request


def test_not_pdf(tmp_path):
    dl, _ = make_dl(
        lambda r: httpx.Response(200, content=b"<html>login</html>", headers={"Content-Type": "text/html"}),
        tmp_path,
    )
    res = dl.download("https://arxiv.org/pdf/1234.5678")
    assert res.error.type == "not_pdf"


def test_timeout_structured(tmp_path):
    def handler(r):
        raise httpx.ReadTimeout("timed out")

    dl, _ = make_dl(handler, tmp_path)
    res = dl.download("https://arxiv.org/pdf/1234.5678")
    assert res.error.type == "timeout"


def test_cache_reuse(tmp_path):
    dl, _ = make_dl(lambda r: httpx.Response(200, content=PDF_BYTES), tmp_path)
    r1 = dl.download("https://arxiv.org/pdf/1234.5678")
    r2 = dl.download("https://arxiv.org/pdf/1234.5678")
    assert r1.error is None
    assert r1.path == r2.path


def test_cache_hit_skips_network(tmp_path):
    calls = []

    def handler(r):
        calls.append(r)
        return httpx.Response(200, content=PDF_BYTES)

    dl, _ = make_dl(handler, tmp_path)
    url = "https://arxiv.org/pdf/1234.5678"
    r1 = dl.download(url)
    assert r1.error is None and len(calls) == 1
    r2 = dl.download(url)
    assert r2.error is None and r2.path == r1.path
    assert r2.cached is True
    assert len(calls) == 1  # served from URL-indexed cache, no second request


def test_cache_index_persists_across_instances(tmp_path):
    def handler(r):
        return httpx.Response(200, content=PDF_BYTES)

    dl1, _ = make_dl(handler, tmp_path)
    url = "https://arxiv.org/pdf/1234.5678"
    r1 = dl1.download(url)

    def boom(r):
        raise AssertionError("network must not be called on a cache hit")

    dl2, _ = make_dl(boom, tmp_path)  # same cache_root, fresh instance
    r2 = dl2.download(url)
    assert r2.error is None and r2.path == r1.path and r2.cached is True


def test_rate_limit_retry_then_success(tmp_path):
    calls = []

    def handler(r):
        calls.append(r)
        if len(calls) == 1:
            return httpx.Response(503, text="busy")
        return httpx.Response(200, content=PDF_BYTES)

    dl, _ = make_dl(handler, tmp_path)
    res = dl.download("https://arxiv.org/pdf/1234.5678")
    assert res.error is None
    assert len(calls) == 2