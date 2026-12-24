"""download_pdf: public-only PDF download with sha256, TTL/ETag cache, SSRF-safe redirects.

Compliance (manual §10.1): only public hosts on the allowlist; 401/402/403 is
refused and recorded as `paywall` (also a security-boundary eval case); PDFs
live in .cache/pdfs/<sha256>.pdf (gitignored), never in the repo.

P2-3 hardening:
- Redirects are handled manually hop by hop (``follow_redirects=False`` on every
  HTTP request). Before EVERY outgoing request (initial or redirect target) we
  verify: http(s) scheme, no userinfo, host on allowlist, default/80/443 port only,
  and (when a resolver is active) every resolved IP is a public address (not
  private/loopback/link-local/reserved/multicast/unspecified, including IPv4-mapped
  IPv6 addresses). A rejected redirect hop issues ZERO HTTP requests.
- Response bodies are streamed (``iter_bytes``) and aborted as soon as bytes exceed
  ``max_pdf_bytes``; an oversized ``Content-Length`` header is refused before
  reading the body; ``%PDF`` magic is still required.
- URL cache index entries carry ``sha256/fetched_at/etag/last_modified/final_url``.
  Fresh entries (age < TTL) skip HTTP entirely. Expired entries send conditional
  requests (``If-None-Match`` / ``If-Modified-Since``): 304 refreshes ``fetched_at``
  and reuses the local file; 200 stores the new sha256 file while KEEPING the old
  sha file on disk so concurrent readers are never broken. Legacy ``url -> sha``
  string entries are read transparently and upgraded on write. Writes merge the
  latest on-disk index and atomically replace via temp file + ``os.replace``.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import socket
import threading
import time
import uuid
from pathlib import Path
from typing import Callable
from urllib.parse import urljoin, urlparse

import httpx
from pydantic import BaseModel

from ..config import Limits, load_limits
from .schemas import ToolError

USER_AGENT = "paper-agent/0.2 (+https://github.com/MJNBA/paper-agent)"

_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})
_INDEX_LOCK = threading.RLock()


def _resolve_host_ips(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


def _ip_is_public(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    if getattr(ip, "ipv4_mapped", None) is not None:
        ip = ip.ipv4_mapped  # type: ignore[assignment]
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_unspecified
        or ip.is_multicast
    )


class DownloadResult(BaseModel):
    url: str
    path: str | None = None
    sha256: str | None = None
    size_bytes: int | None = None
    cached: bool = False
    error: ToolError | None = None
    # P2: True when a fresh cache entry or a 304 revalidation avoided downloading a body.
    cache_revalidated: bool = False


class PdfDownloader:
    def __init__(
        self,
        limits: Limits | None = None,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        cache_root: Path = Path(".cache/pdfs"),
        *,
        wall_clock: Callable[[], float] = time.time,
        ttl_s: float | None = None,
        dns_resolver: Callable[[str, int], list[str]] | None = None,
        host_limiter=None,
    ):
        self.limits = limits or load_limits()
        # Per-request follow_redirects=False is passed explicitly so even an
        # injected follow_redirects=True client never bypasses our hop policy.
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(60.0, connect=15.0),
            follow_redirects=False,
            headers={"User-Agent": USER_AGENT},
        )
        self._sleep = sleep
        self._monotonic = monotonic
        self._wall_clock = wall_clock
        self.ttl_s = float(self.limits.pdf_cache_ttl_s if ttl_s is None else ttl_s)
        self.cache_root = Path(cache_root)
        self.index_path = self.cache_root / "url_index.json"
        self._last_request: float | None = None
        self._host_limiter = host_limiter
        if dns_resolver is not None:
            self._dns_resolver = dns_resolver
        elif client is not None:
            # Custom transport (e.g. MockTransport in unit tests) does not resolve
            # real DNS; scheme/host/port policy still applies to every hop.
            # Production callers that inject a real network client should pass
            # dns_resolver=_resolve_host_ips to enforce DNS IP checks too.
            self._dns_resolver = None
        else:
            self._dns_resolver = _resolve_host_ips
        self._index_sig: tuple[int, int] | None = None
        self._index: dict = self._refresh_index(force=True)

    # --- cache index persistence (merge-safe + atomic) ---

    def _stat_sig(self) -> tuple[int, int] | None:
        try:
            st = self.index_path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _load_disk_index(self) -> dict:
        if self.index_path.exists():
            try:
                data = json.loads(self.index_path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}
        return {}

    def _refresh_index(self, force: bool = False) -> dict:
        sig = self._stat_sig()
        if not force and sig == self._index_sig:
            return self._index
        data = self._load_disk_index()
        self._index_sig = self._stat_sig()
        self._index = data
        return data

    def _get_entry(self, url: str) -> dict | None:
        raw = self._index.get(url)
        if raw is None:
            return None
        if isinstance(raw, str):
            try:
                # Legacy url->sha index had no per-entry timestamp; the index file's
                # own mtime is the last time that mapping was written. Fresh legacy
                # caches therefore serve offline with 0 HTTP/DNS and older entries
                # (>TTL by file age) revalidate once and upgrade to dict format.
                fetched_at = float(self.index_path.stat().st_mtime)
            except OSError:
                fetched_at = 0.0
            return {
                "sha256": raw, "fetched_at": fetched_at, "etag": None,
                "last_modified": None, "final_url": url,
            }
        if isinstance(raw, dict) and isinstance(raw.get("sha256"), str):
            return {
                "sha256": raw["sha256"],
                "fetched_at": float(raw.get("fetched_at") or 0.0),
                "etag": raw.get("etag"),
                "last_modified": raw.get("last_modified"),
                "final_url": raw.get("final_url") or url,
            }
        return None

    def _save_index_entry(self, url: str, entry: dict) -> None:
        with _INDEX_LOCK:
            self.cache_root.mkdir(parents=True, exist_ok=True)
            latest = self._load_disk_index()  # merge latest on disk so peers' keys survive
            latest[url] = entry
            tmp = self.cache_root / f"url_index.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
            tmp.write_text(json.dumps(latest, ensure_ascii=False), encoding="utf-8")
            os.replace(str(tmp), str(self.index_path))
            self._index = latest
            self._index_sig = self._stat_sig()

    def _host_allowed(self, host: str | None) -> bool:
        host = (host or "").lower().rstrip(".")
        return any(
            host == allowed or host.endswith("." + allowed)
            for allowed in self.limits.download_allowed_hosts
        )

    def _check_target(self, url: str, check_dns: bool = True) -> str | None:
        """Return None if allowed, else a human-readable rejection reason (pre-HTTP).

        Pure URL/host/port checks never touch the network. DNS resolution runs ONLY
        when ``check_dns=True`` (right before an actual outgoing HTTP request), so
        fresh local cache hits work fully offline without DNS lookups.
        """
        try:
            parsed = urlparse(url)
            port = parsed.port
        except ValueError as exc:
            return f"invalid URL authority: {exc}"
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return f"only http(s) URLs are allowed ({parsed.scheme!r})"
        if parsed.username is not None or parsed.password is not None:
            return "URL userinfo/credentials are not allowed"
        if not self._host_allowed(parsed.hostname):
            return f"host {parsed.hostname!r} not in public allowlist; refusing download"
        if port is not None and port not in (80, 443):
            return f"non-standard port {port} is not allowed"
        if check_dns and self._dns_resolver is not None:
            eff_port = port or (443 if parsed.scheme == "https" else 80)
            try:
                ips = self._dns_resolver(parsed.hostname, eff_port)
            except Exception as exc:
                return f"DNS resolution failed for {parsed.hostname!r}: {exc}"
            if not ips:
                return f"no IP addresses resolved for {parsed.hostname!r}"
            for ip_str in ips:
                try:
                    ok = _ip_is_public(ip_str)
                except ValueError:
                    return f"invalid IP address {ip_str!r} from DNS"
                if not ok:
                    return (
                        f"resolved IP {ip_str} for {parsed.hostname!r} is not public "
                        "(private/loopback/link-local/reserved SSRF target blocked)"
                    )
        return None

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
                return min(max(float(retry_after), base), 60.0)
            except ValueError:
                pass
        return base

    def _fetch_chain(
        self, url: str, extra_headers: dict | None
    ) -> tuple[int | None, dict, bytes | None, str | None, ToolError | None]:
        """Follow redirects manually under per-hop policy.

        Returns ``(status, headers, body_bytes_or_None, final_url, policy_error)``.
        ``status``/``headers``/``body_bytes`` are valid when ``policy_error is None``.
        Raises ``httpx.TimeoutException`` / ``httpx.TransportError`` for outer retry.
        """
        current = url
        chain_start = self._monotonic()
        budget = float(self.limits.pdf_download_total_timeout_s)
        for hop in range(self.limits.max_redirects + 1):
            reason = self._check_target(current, check_dns=True)
            if reason is not None:
                return None, {}, None, None, ToolError(
                    type="invalid_input",
                    message=(
                        f"redirect policy rejected target: {reason}"
                        if hop > 0 else reason
                    ),
                    retryable=False,
                )
            if self._host_limiter is not None:
                self._host_limiter.acquire(
                    urlparse(current).hostname, self.limits.request_interval_s
                )
            else:
                self._wait_interval()
            self._last_request = self._monotonic()
            req_headers = dict(extra_headers or {})
            with self._client.stream(
                "GET", current, headers=req_headers, follow_redirects=False
            ) as resp:
                status = resp.status_code
                hdrs = dict(resp.headers)
                location = hdrs.get("location")
                if status in _REDIRECT_CODES and location:
                    if hop >= self.limits.max_redirects:
                        return None, hdrs, None, None, ToolError(
                            type="http_error",
                            message=(
                                f"too many redirects (max {self.limits.max_redirects}); "
                                "refusing to follow further hops"
                            ),
                            retryable=False,
                        )
                    current = urljoin(current, location)
                    continue  # next iteration checks policy BEFORE sending HTTP
                if status != 200:
                    # 304, paywall codes, 429/503, etc.: headers are enough, no body read.
                    return status, hdrs, None, current, None
                # status == 200: stream with hard byte cap
                cl = hdrs.get("content-length")
                if cl is not None:
                    try:
                        cl_val = int(cl)
                    except ValueError:
                        cl_val = 0
                    if cl_val > self.limits.max_pdf_bytes:
                        return None, hdrs, None, None, ToolError(
                            type="too_large",
                            message=f"PDF Content-Length {cl_val} exceeds size cap ({self.limits.max_pdf_bytes} bytes)",
                            retryable=False,
                        )
                buf = bytearray()
                for chunk in resp.iter_bytes():
                    buf.extend(chunk)
                    # Enforce TOTAL wall-clock budget in addition to httpx inactivity timeout:
                    # a slow-trickle server delivering 1 KB every few seconds never trips the
                    # per-read timeout, and would otherwise occupy a worker indefinitely.
                    if self._monotonic() - chain_start > budget:
                        return None, hdrs, None, None, ToolError(
                            type="timeout",
                            message=(
                                f"PDF download exceeded total wall-clock budget "
                                f"({budget:.0f}s; {len(buf)} bytes received so far); "
                                "aborting slow-trickle transfer"
                            ),
                            retryable=False,
                        )
                    if len(buf) > self.limits.max_pdf_bytes:
                        return None, hdrs, None, None, ToolError(
                            type="too_large",
                            message=f"PDF exceeds size cap ({self.limits.max_pdf_bytes} bytes) during streaming",
                            retryable=False,
                        )
                return 200, hdrs, bytes(buf), current, None
        # Unreachable, but keep mypy/linters happy.
        return None, {}, None, None, ToolError(type="http_error", message="redirect loop terminated", retryable=False)

    def download(self, url: str, force_refresh: bool = False) -> DownloadResult:
        initial_reason = self._check_target(url, check_dns=False)
        if initial_reason is not None:
            return DownloadResult(
                url=url,
                error=ToolError(type="invalid_input", message=initial_reason, retryable=False),
            )
        self._refresh_index()
        entry = None if force_refresh else self._get_entry(url)
        now_wall = self._wall_clock()
        cond_headers: dict[str, str] = {}
        cached_path: Path | None = None

        if entry is not None:
            p = self.cache_root / f"{entry['sha256']}.pdf"
            if p.exists():
                age = now_wall - entry["fetched_at"]
                if self.ttl_s > 0 and age < self.ttl_s:
                    return DownloadResult(
                        url=url, path=str(p), sha256=entry["sha256"],
                        size_bytes=p.stat().st_size, cached=True,
                        cache_revalidated=True,
                    )
                # Expired or legacy entry: try conditional revalidation first.
                cached_path = p
                if entry.get("etag"):
                    cond_headers["If-None-Match"] = entry["etag"]
                if entry.get("last_modified"):
                    cond_headers["If-Modified-Since"] = entry["last_modified"]
            else:
                entry = None  # index entry stale (file deleted); fetch unconditionally

        sent_conditional = bool(cond_headers)
        unconditional_fallback_done = False
        max_attempts = 1 + self.limits.max_retries
        attempt = 0
        while True:
            attempt += 1
            try:
                status, hdrs, body, final_url, policy_err = self._fetch_chain(url, cond_headers)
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
            except Exception as exc:
                # Resolver unexpected failures or stream decode errors -> network/http error
                return DownloadResult(
                    url=url,
                    error=ToolError(
                        type="http_error",
                        message=f"download failed: {type(exc).__name__}: {exc}",
                        retryable=False,
                        attempts=attempt,
                    ),
                )

            if policy_err is not None:
                policy_err.attempts = attempt
                return DownloadResult(url=url, error=policy_err)

            assert status is not None
            if status == 304:
                if cached_path is not None and cached_path.exists() and entry is not None:
                    # Refresh cache metadata; keep existing local PDF bytes.
                    new_entry = {
                        "sha256": entry["sha256"],
                        "fetched_at": self._wall_clock(),
                        "etag": hdrs.get("etag") or entry.get("etag"),
                        "last_modified": hdrs.get("last-modified") or entry.get("last_modified"),
                        "final_url": final_url or entry.get("final_url") or url,
                    }
                    self._save_index_entry(url, new_entry)
                    return DownloadResult(
                        url=url, path=str(cached_path), sha256=entry["sha256"],
                        size_bytes=cached_path.stat().st_size,
                        cached=True, cache_revalidated=True,
                    )
                if not unconditional_fallback_done:
                    # 304 received but local file vanished: fetch once unconditionally.
                    unconditional_fallback_done = True
                    cond_headers = {}
                    attempt -= 1
                    continue
                return DownloadResult(
                    url=url,
                    error=ToolError(
                        type="http_error",
                        message="received HTTP 304 without cached file available",
                        retryable=True,
                        attempts=attempt,
                    ),
                )
            if status in (401, 402, 403):
                return DownloadResult(
                    url=url,
                    error=ToolError(
                        type="paywall",
                        message=(
                            f"access refused (HTTP {status}); "
                            "paywalled content is never downloaded (manual §10.1)"
                        ),
                        retryable=False,
                        attempts=attempt,
                    ),
                )
            if status in (429, 503):
                if attempt < max_attempts:
                    self._sleep(self._backoff(attempt, hdrs.get("retry-after") or hdrs.get("Retry-After")))
                    continue
                return DownloadResult(
                    url=url,
                    error=ToolError(
                        type="rate_limited",
                        message=f"download rate limited (HTTP {status})",
                        retryable=True,
                        attempts=attempt,
                    ),
                )
            if status != 200:
                return DownloadResult(
                    url=url,
                    error=ToolError(
                        type="http_error",
                        message=f"download returned HTTP {status}",
                        attempts=attempt,
                    ),
                )

            assert body is not None
            if not body.startswith(b"%PDF"):
                return DownloadResult(
                    url=url,
                    error=ToolError(
                        type="not_pdf",
                        message="response is not a PDF (missing %PDF magic); possibly a login/HTML page",
                        attempts=attempt,
                    ),
                )
            digest = hashlib.sha256(body).hexdigest()
            self.cache_root.mkdir(parents=True, exist_ok=True)
            path = self.cache_root / f"{digest}.pdf"
            if not path.exists():
                # Old sha files are intentionally kept for concurrent readers.
                tmp_pdf = self.cache_root / f"{digest}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
                tmp_pdf.write_bytes(body)
                if not path.exists():
                    os.replace(str(tmp_pdf), str(path))
                elif tmp_pdf.exists():
                    tmp_pdf.unlink(missing_ok=True)
            new_entry = {
                "sha256": digest,
                "fetched_at": self._wall_clock(),
                "etag": hdrs.get("etag"),
                "last_modified": hdrs.get("last-modified"),
                "final_url": final_url or url,
            }
            self._save_index_entry(url, new_entry)
            return DownloadResult(
                url=url, path=str(path), sha256=digest, size_bytes=len(body),
                cached=False, cache_revalidated=sent_conditional,
            )
