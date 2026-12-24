"""search_papers: arXiv API with dedup, request interval, retries, structured errors.

Terms verified 2026-12-23 against https://info.arxiv.org/help/api/user-manual.html:
3-second delay between consecutive calls encouraged; sortBy=relevance supported;
invalid params yield HTTP 400. arXiv requires the acknowledgment "Thank you to
arXiv for use of its open access interoperability." (carried in README).
"""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from typing import Callable

import httpx

from ..config import Limits, load_limits
from .schemas import Paper, SearchResult, ToolError

ARXIV_API_URL = "https://export.arxiv.org/api/query"
USER_AGENT = "paper-agent/0.1 (+https://github.com/MJNBA/paper-agent)"

_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "opensearch": "http://a9.com/-/spec/opensearch/1.1/",
    "arxiv": "http://arxiv.org/schemas/atom",
}

_FIELD_PREFIX = re.compile(r"^\s*(ti|au|abs|co|jr|cat|rn|id|all)\s*:", re.IGNORECASE)
_ID_RE = re.compile(r"arxiv\.org/abs/(.+?)(v\d+)?$", re.IGNORECASE)


def build_search_query(query: str) -> str:
    """Plain topic -> AND of all: terms; prefixed advanced query passes through."""
    q = query.strip()
    if _FIELD_PREFIX.match(q):
        return q
    terms = [t for t in re.split(r"\s+", q) if t]
    return " AND ".join(f"all:{t}" for t in terms)


def _norm_whitespace(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _parse_entry(entry: ET.Element) -> Paper | None:
    raw_id = _norm_whitespace(entry.findtext("atom:id", namespaces=_NS))
    m = _ID_RE.search(raw_id)
    if not m:
        return None
    bare, version = m.group(1), m.group(2)
    title = _norm_whitespace(entry.findtext("atom:title", namespaces=_NS))
    if not title:
        return None
    published = _norm_whitespace(entry.findtext("atom:published", namespaces=_NS))
    if not published[:4].isdigit():
        published = _norm_whitespace(entry.findtext("atom:updated", namespaces=_NS))
    if not published[:4].isdigit():
        return None
    pdf_url = None
    for link in entry.findall("atom:link", _NS):
        if link.get("title") == "pdf":
            pdf_url = link.get("href")
    authors = [
        _norm_whitespace(a.findtext("atom:name", namespaces=_NS))
        for a in entry.findall("atom:author", _NS)
    ]
    primary = entry.find("arxiv:primary_category", _NS)
    return Paper(
        paper_id=f"arxiv:{bare}",
        title=title,
        authors=[a for a in authors if a],
        year=int(published[:4]),
        abstract=_norm_whitespace(entry.findtext("atom:summary", namespaces=_NS)),
        abs_url=f"https://arxiv.org/abs/{bare}{version or ''}",
        pdf_url=pdf_url,
        primary_category=primary.get("term") if primary is not None else None,
        version=version,
    )


class ArxivSearcher:
    """arXiv client enforcing the official 3s interval, retries and dedup.

    ``sleep`` / ``monotonic`` are injectable for deterministic tests.
    All failure paths return structured errors, never uncaught exceptions.
    """

    def __init__(
        self,
        limits: Limits | None = None,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        host_limiter=None,
    ):
        self.limits = limits or load_limits()
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(30.0, connect=10.0),
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
        )
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_request: float | None = None
        self._host_limiter = host_limiter

    def _wait_interval(self) -> None:
        if self._host_limiter is not None:
            from urllib.parse import urlparse

            self._host_limiter.acquire(
                urlparse(ARXIV_API_URL).hostname, self.limits.request_interval_s
            )
            return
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

    def search(
        self, query: str, max_results: int | None = None, sort_by: str = "relevance"
    ) -> SearchResult:
        if not query or not query.strip():
            return SearchResult(
                query=query,
                error=ToolError(type="invalid_input", message="query must not be empty"),
            )
        top_k = max_results if max_results is not None else self.limits.search_top_k
        if top_k <= 0:
            return SearchResult(
                query=query,
                error=ToolError(type="invalid_input", message="max_results must be positive"),
            )
        params = {
            "search_query": build_search_query(query),
            "start": 0,
            "max_results": top_k,
            "sortBy": sort_by,
            "sortOrder": "descending",
        }
        max_attempts = 1 + self.limits.max_retries
        attempt = 0
        while True:
            attempt += 1
            self._wait_interval()
            self._last_request = self._monotonic()
            try:
                resp = self._client.get(ARXIV_API_URL, params=params)
            except httpx.TimeoutException:
                if attempt < max_attempts:
                    self._sleep(self._backoff(attempt))
                    continue
                return SearchResult(
                    query=query,
                    attempts=attempt,
                    error=ToolError(
                        type="timeout",
                        message="arXiv request timed out after retries",
                        retryable=True,
                        attempts=attempt,
                    ),
                )
            except httpx.TransportError as exc:
                if attempt < max_attempts:
                    self._sleep(self._backoff(attempt))
                    continue
                return SearchResult(
                    query=query,
                    attempts=attempt,
                    error=ToolError(
                        type="network",
                        message=f"network error: {exc}",
                        retryable=True,
                        attempts=attempt,
                    ),
                )
            if resp.status_code in (429, 503):
                if attempt < max_attempts:
                    self._sleep(self._backoff(attempt, resp.headers.get("Retry-After")))
                    continue
                return SearchResult(
                    query=query,
                    attempts=attempt,
                    error=ToolError(
                        type="rate_limited",
                        message=f"arXiv rate limited (HTTP {resp.status_code}) after {attempt} attempts",
                        retryable=True,
                        attempts=attempt,
                    ),
                )
            if resp.status_code != 200:
                return SearchResult(
                    query=query,
                    attempts=attempt,
                    error=ToolError(
                        type="http_error",
                        message=f"arXiv returned HTTP {resp.status_code}: {resp.text[:200]}",
                        retryable=False,
                        attempts=attempt,
                    ),
                )
            try:
                root = ET.fromstring(resp.text)
            except ET.ParseError as exc:
                return SearchResult(
                    query=query,
                    attempts=attempt,
                    error=ToolError(
                        type="parse_error",
                        message=f"failed to parse Atom response: {exc}",
                        attempts=attempt,
                    ),
                )
            total_el = root.find("opensearch:totalResults", _NS)
            total = None
            if total_el is not None and (total_el.text or "").strip().isdigit():
                total = int(total_el.text.strip())
            papers: list[Paper] = []
            seen: set[str] = set()
            for entry in root.findall("atom:entry", _NS):
                try:
                    paper = _parse_entry(entry)
                except Exception:
                    paper = None  # skip malformed entry; feed-level errors handled above
                if paper is None or paper.paper_id in seen:
                    continue
                seen.add(paper.paper_id)
                papers.append(paper)
                if len(papers) >= top_k:
                    break
            if not papers:
                return SearchResult(
                    query=query,
                    total_found=total,
                    attempts=attempt,
                    error=ToolError(
                        type="empty_result",
                        message=f"arXiv returned 0 usable entries for query {query!r}",
                        attempts=attempt,
                    ),
                )
            return SearchResult(query=query, papers=papers, total_found=total, attempts=attempt)