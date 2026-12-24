"""OpenAlex search: metadata, inverted-index abstracts, polite pool, citation graph.

Official terms (verified 2026-12-23, docs.openalex.org): no API key required;
max 10 requests/second and 100,000 calls/day (429 beyond); mailto parameter or
User-Agent email enters the polite pool. Interval configured via
limits.openalex_request_interval_s (default 0.2s <= 10/s).
"""

from __future__ import annotations

import os
import re
import time
from typing import Callable

import httpx

from ..config import Limits, load_limits
from .schemas import Paper, SearchResult, ToolError

BASE = "https://api.openalex.org/works"
USER_AGENT = "paper-agent/0.3 (+https://github.com/MJNBA/paper-agent)"
_ARXIV_DOI = re.compile(r"10\.48550/arXiv\.(\d{4}\.\d{4,5}(?:v\d+)?)", re.I)
_ARXIV_URL = re.compile(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5}(?:v\d+)?)", re.I)


def _strip_version(bare: str) -> str:
    return re.sub(r"v\d+$", "", bare, flags=re.I)


def reconstruct_abstract(inverted: dict | None) -> str:
    if not inverted:
        return ""
    size = max((max(pos) for pos in inverted.values()), default=-1) + 1
    words = [""] * size
    for word, positions in inverted.items():
        for pos in positions:
            if 0 <= pos < size:
                words[pos] = word
    return " ".join(w for w in words if w)


def map_work(w: dict) -> Paper | None:
    """Map one OpenAlex work to Paper; skip works lacking title/year (honest)."""
    title = (w.get("title") or "").strip()
    year = w.get("publication_year")
    if not title or not isinstance(year, int):
        return None
    wid = (w.get("id") or "").rsplit("/", 1)[-1]
    doi = (w.get("doi") or "").replace("https://doi.org/", "").strip() or None
    primary = w.get("primary_location") or {}
    best_oa = w.get("best_oa_location") or {}
    landing = primary.get("landing_page_url") or ""
    pdf_url = best_oa.get("pdf_url") or primary.get("pdf_url")
    arxiv_bare = None
    if doi:
        m = _ARXIV_DOI.search(doi)
        if m:
            arxiv_bare = m.group(1)
    if not arxiv_bare:
        for u in (landing, pdf_url or ""):
            m = _ARXIV_URL.search(u or "")
            if m:
                arxiv_bare = m.group(1)
                break
    paper_id = f"arxiv:{_strip_version(arxiv_bare)}" if arxiv_bare else f"openalex:{wid}"
    abs_url = landing or (f"https://doi.org/{doi}" if doi else f"https://openalex.org/{wid}")
    if not abs_url.startswith(("http://", "https://")):
        abs_url = f"https://openalex.org/{wid}"
    authors = [
        a.get("author", {}).get("display_name", "")
        for a in (w.get("authorships") or [])
        if a.get("author", {}).get("display_name")
    ]
    return Paper(
        paper_id=paper_id,
        title=title,
        authors=authors,
        year=year,
        abstract=reconstruct_abstract(w.get("abstract_inverted_index")),
        abs_url=abs_url,
        pdf_url=pdf_url,
        source="openalex",
        sources=["openalex"],
        doi=doi,
        cited_by_count=w.get("cited_by_count"),
    )


class OpenAlexSearcher:
    def __init__(
        self,
        limits: Limits | None = None,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        mailto: str | None = None,
        host_limiter=None,
    ):
        self.limits = limits or load_limits()
        self._host_limiter = host_limiter
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(30.0, connect=10.0),
            headers={"User-Agent": USER_AGENT},
        )
        self._sleep = sleep
        self._monotonic = monotonic
        self.mailto = mailto if mailto is not None else (os.environ.get("OPENALEX_MAILTO") or None)
        self._last_request: float | None = None

    def _wait_interval(self) -> None:
        if self._host_limiter is not None:
            self._host_limiter.acquire("api.openalex.org", self.limits.openalex_request_interval_s)
            return
        if self._last_request is None:
            return
        remaining = self.limits.openalex_request_interval_s - (self._monotonic() - self._last_request)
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

    def _get(self, url: str, params: dict) -> tuple[dict | None, ToolError | None, int]:
        if self.mailto:
            params = {**params, "mailto": self.mailto}
        max_attempts = 1 + self.limits.max_retries
        attempt = 0
        while True:
            attempt += 1
            self._wait_interval()
            self._last_request = self._monotonic()
            try:
                resp = self._client.get(url, params=params)
            except httpx.TimeoutException:
                if attempt < max_attempts:
                    self._sleep(self._backoff(attempt))
                    continue
                return None, ToolError(type="timeout", message="OpenAlex timed out", retryable=True, attempts=attempt), attempt
            except httpx.TransportError as exc:
                if attempt < max_attempts:
                    self._sleep(self._backoff(attempt))
                    continue
                return None, ToolError(type="network", message=f"OpenAlex network error: {exc}", retryable=True, attempts=attempt), attempt
            if resp.status_code in (429, 503):
                if attempt < max_attempts:
                    self._sleep(self._backoff(attempt, resp.headers.get("Retry-After")))
                    continue
                return None, ToolError(type="rate_limited", message=f"OpenAlex HTTP {resp.status_code}", retryable=True, attempts=attempt), attempt
            if resp.status_code != 200:
                return None, ToolError(type="http_error", message=f"OpenAlex HTTP {resp.status_code}", attempts=attempt), attempt
            try:
                return resp.json(), None, attempt
            except ValueError as exc:
                return None, ToolError(type="parse_error", message=f"OpenAlex bad JSON: {exc}", attempts=attempt), attempt

    def search(self, query: str, max_results: int | None = None) -> SearchResult:
        q = (query or "").strip()
        if not q:
            return SearchResult(query=query, error=ToolError(type="invalid_input", message="query must not be empty"))
        top_k = max_results or self.limits.search_top_k
        data, err, attempts = self._get(BASE, {"search": q, "per-page": min(top_k, 50)})
        if err is not None:
            return SearchResult(query=query, error=err, attempts=attempts)
        results = data.get("results", [])
        papers = [p for p in (map_work(w) for w in results) if p is not None]
        if not papers:
            return SearchResult(
                query=query,
                error=ToolError(type="empty_result", message="OpenAlex returned no mappable works"),
                attempts=attempts,
            )
        return SearchResult(query=query, papers=papers, total_found=data.get("meta", {}).get("count"), attempts=attempts)

    def get_work(self, work_id: str) -> dict | None:
        wid = work_id.split(":")[-1]
        data, err, _ = self._get(f"{BASE}/{wid}", {})
        return data if err is None else None

    def get_works(self, work_ids: list[str]) -> list[dict]:
        if not work_ids:
            return []
        wids = [w.split(":")[-1] for w in work_ids]
        data, err, _ = self._get(BASE, {"filter": "ids.openalex:" + "|".join(wids), "per-page": min(len(wids), 50)})
        if err is not None or data is None:
            return []
        return data.get("results", [])

    def get_citing(self, work_id: str, per_page: int = 10) -> list[dict]:
        wid = work_id.split(":")[-1]
        data, err, _ = self._get(BASE, {"filter": f"cites:{wid}", "per-page": per_page})
        if err is not None or data is None:
            return []
        return data.get("results", [])