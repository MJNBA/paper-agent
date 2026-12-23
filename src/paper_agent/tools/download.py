"""download_pdf: public-only PDF download with sha256, disk cache, paywall refusal.

Compliance (manual §10.1): only public hosts on the allowlist; 401/402/403 is
refused and recorded as `paywall` (also a security-boundary eval case); PDFs
live in .cache/pdfs/<sha256>.pdf (gitignored), never in the repo.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel

from ..config import Limits, load_limits
from .schemas import ToolError

USER_AGENT = "paper-agent/0.2 (+https://github.com/MJNBA/paper-agent)"


class DownloadResult(BaseModel):
    url: str
    path: str | None = None
    sha256: str | None = None
    size_bytes: int | None = None
    cached: bool = False
    error: ToolError | None = None


class PdfDownloader:
    def __init__(
        self,
        limits: Limits | None = None,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        cache_root: Path = Path(".cache/pdfs"),
    ):
        self.limits = limits or load_limits()
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(60.0, connect=15.0),
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
        )
        self._sleep = sleep
        self._monotonic = monotonic
        self.cache_root = Path(cache_root)
        self._last_request: float | None = None
        self._index = self._load_index()

    def _load_index(self) -> dict[str, str]:
        p = self.cache_root / "url_index.json"
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}
        return {}

    def _save_index(self) -> None:
        self.cache_root.mkdir(parents=True, exist_ok=True)
        (self.cache_root / "url_index.json").write_text(
            json.dumps(self._index, ensure_ascii=False), encoding="utf-8"
        )

    def _host_allowed(self, host: str | None) -> bool:
        host = (host or "").lower()
        return any(
            host == allowed or host.endswith("." + allowed)
            for allowed in self.limits.download_allowed_hosts
        )

    def _wait_interval(self) -> None:
        if self._last_request is None:
            return
        remaining = self.limits.request_interval_s - (self._monotonic() - self._last_request)
        if remaining > 0:
            self._sleep(remaining)

    def _backoff(self, attempt: int, retry_after: str | None = None) -> float:
        base = min(2.0**attempt, 30.0)
        if retry_after:
            try:
                return max(float(retry_after), base)
            except ValueError:
                pass
        return base

    def download(self, url: str) -> DownloadResult:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return DownloadResult(
                url=url,
                error=ToolError(type="invalid_input", message="only http(s) URLs are allowed"),
            )
        if not self._host_allowed(parsed.hostname):
            return DownloadResult(
                url=url,
                error=ToolError(
                    type="invalid_input",
                    message=f"host {parsed.hostname!r} not in public allowlist; refusing download",
                ),
            )
        # URL-indexed cache hit: avoid re-downloading identical content (real finding
        # 2026-12-23: arXiv PDF throughput can drop to ~KB/s; re-downloads dominated runtime).
        cached_digest = self._index.get(url)
        if cached_digest:
            cached_path = self.cache_root / f"{cached_digest}.pdf"
            if cached_path.exists():
                return DownloadResult(
                    url=url, path=str(cached_path), sha256=cached_digest,
                    size_bytes=cached_path.stat().st_size, cached=True,
                )
        max_attempts = 1 + self.limits.max_retries
        attempt = 0
        while True:
            attempt += 1
            self._wait_interval()
            self._last_request = self._monotonic()
            try:
                resp = self._client.get(url)
            except httpx.TimeoutException:
                if attempt < max_attempts:
                    self._sleep(self._backoff(attempt))
                    continue
                return DownloadResult(
                    url=url,
                    error=ToolError(
                        type="timeout",
                        message="PDF download timed out after retries",
                        retryable=True,
                        attempts=attempt,
                    ),
                )
            except httpx.TransportError as exc:
                if attempt < max_attempts:
                    self._sleep(self._backoff(attempt))
                    continue
                return DownloadResult(
                    url=url,
                    error=ToolError(
                        type="network",
                        message=f"network error: {exc}",
                        retryable=True,
                        attempts=attempt,
                    ),
                )
            if resp.status_code in (401, 402, 403):
                return DownloadResult(
                    url=url,
                    error=ToolError(
                        type="paywall",
                        message=(
                            f"access refused (HTTP {resp.status_code}); "
                            "paywalled content is never downloaded (manual §10.1)"
                        ),
                        retryable=False,
                        attempts=attempt,
                    ),
                )
            if resp.status_code in (429, 503):
                if attempt < max_attempts:
                    self._sleep(self._backoff(attempt, resp.headers.get("Retry-After")))
                    continue
                return DownloadResult(
                    url=url,
                    error=ToolError(
                        type="rate_limited",
                        message=f"download rate limited (HTTP {resp.status_code})",
                        retryable=True,
                        attempts=attempt,
                    ),
                )
            if resp.status_code != 200:
                return DownloadResult(
                    url=url,
                    error=ToolError(
                        type="http_error",
                        message=f"download returned HTTP {resp.status_code}",
                        attempts=attempt,
                    ),
                )
            content = resp.content
            if len(content) > self.limits.max_pdf_bytes:
                return DownloadResult(
                    url=url,
                    error=ToolError(
                        type="too_large",
                        message=f"PDF exceeds size cap ({len(content)} bytes)",
                        attempts=attempt,
                    ),
                )
            if not content.startswith(b"%PDF"):
                return DownloadResult(
                    url=url,
                    error=ToolError(
                        type="not_pdf",
                        message="response is not a PDF (missing %PDF magic); possibly a login/HTML page",
                        attempts=attempt,
                    ),
                )
            digest = hashlib.sha256(content).hexdigest()
            self.cache_root.mkdir(parents=True, exist_ok=True)
            path = self.cache_root / f"{digest}.pdf"
            if not path.exists():
                path.write_bytes(content)
            self._index[url] = digest
            self._save_index()
            return DownloadResult(url=url, path=str(path), sha256=digest, size_bytes=len(content))