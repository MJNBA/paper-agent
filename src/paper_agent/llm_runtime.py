"""LLM resilience runtime shared by Reader extraction and Reviewer.

Capabilities (P2-2):
- Explicit per-request timeout and SDK ``max_retries=0`` at client construction so
  outer bounded retries never multiply hidden SDK retries.
- Thread-safe three-state circuit breaker (``closed`` -> ``open`` -> ``half_open``):
  * counted toward opening: HTTP 401/402/408/429/5xx and timeout/connection errors;
  * NOT counted (nor retried): HTTP 400/403/404/422 and generic ``RuntimeError``;
  * ``open`` rejects locally without HTTP while cooldown remains (protects an empty
    account / rate-limited endpoint from per-batch retry storms, e.g. HTTP 402);
  * cooldown expiry admits exactly ONE half-open probe; concurrent callers are
    rejected locally while the probe is in flight; probe success closes breaker,
    probe failure immediately re-opens it with fresh cooldown.
- Bounded retry with exponential backoff + optional jitter and ``Retry-After``
  (capped at 60s). ``sleep``/``jitter``/``monotonic`` are injectable so unit tests
  never actually wait.
- Opt-in SQLite result cache (``LLMResultCache``). Disabled whenever ``llm_cache``
  is ``None`` (the default for CLI, evaluations and ablations). Key hashes full
  messages (which embed system prompt and claim/page text) + model + temperature +
  max_tokens + response_format + namespace. Cache hits report 0 real tokens.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import random
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import httpx

try:  # openai is a direct dependency, but guard import for resilient typing
    import openai as _openai
except Exception:  # pragma: no cover
    _openai = None

STATE_METRIC_VALUE = {"closed": 0, "half_open": 1, "open": 2}

RETRYABLE_HTTP_CODES = frozenset({408, 409, 429})
CIRCUIT_HTTP_CODES = frozenset({401, 402, 408, 429})


class CircuitOpenError(Exception):
    """Local rejection by the circuit breaker — zero HTTP requests were made."""

    def __init__(self, state: str, remaining_s: float = 0.0):
        self.state = state
        self.remaining_s = round(max(0.0, remaining_s), 3)
        super().__init__(
            f"LLM circuit breaker is {state}; request rejected locally "
            f"(cooldown remaining ~{self.remaining_s}s, 0 HTTP attempts)"
        )


def _status_code(exc: BaseException) -> int | None:
    code = getattr(exc, "status_code", None)
    if isinstance(code, int):
        return code
    resp = getattr(exc, "response", None)
    rc = getattr(resp, "status_code", None) if resp is not None else None
    return rc if isinstance(rc, int) else None


def is_timeout_or_connection_error(exc: BaseException) -> bool:
    classes: tuple[type, ...] = (TimeoutError, httpx.TimeoutException, httpx.TransportError)
    if _openai is not None:
        classes = classes + (_openai.APIConnectionError, _openai.APITimeoutError)
    return isinstance(exc, classes)


def is_retryable_error(exc: BaseException) -> bool:
    """Only transient HTTP statuses and timeout/connection errors are retried."""
    code = _status_code(exc)
    if code is not None:
        return code in RETRYABLE_HTTP_CODES or 500 <= code < 600
    return is_timeout_or_connection_error(exc)


def counts_for_circuit(exc: BaseException) -> bool:
    """Only endpoint/account/availability failures trip the breaker (not 400/404)."""
    code = _status_code(exc)
    if code is not None:
        return code in CIRCUIT_HTTP_CODES or 500 <= code < 600
    return is_timeout_or_connection_error(exc)


def _retry_after_seconds(exc: BaseException) -> float | None:
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None) if resp is not None else None
    if headers is None:
        headers = getattr(exc, "headers", None)
    if headers is None or not hasattr(headers, "get"):
        return None
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if raw is None:
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if val < 0:
        return None
    return min(val, 60.0)


class CircuitBreaker:
    """Thread-safe circuit breaker. ``allow()`` permits MUST be paired with exactly
    one ``report_success`` or ``report_failure`` on that attempt so half-open single
    probe permits are never leaked on code paths that swallow exceptions."""

    def __init__(
        self,
        failure_threshold: int = 5,
        cooldown_s: float = 60.0,
        monotonic: Callable[[], float] = time.monotonic,
        on_transition: Callable[[str, str], None] | None = None,
    ):
        self.failure_threshold = max(1, int(failure_threshold))
        self.cooldown_s = float(cooldown_s)
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._on_transition = on_transition
        self.state = "closed"
        self.consecutive_failures = 0
        self.opened_at: float | None = None
        self.half_open_in_flight = False
        self.transition_counts = {"closed": 0, "open": 0, "half_open": 0}

    def _transition_locked(self, new_state: str) -> tuple[str, str] | None:
        old = self.state
        if old == new_state:
            return None
        self.state = new_state
        self.transition_counts[new_state] = self.transition_counts.get(new_state, 0) + 1
        return (old, new_state)

    def _emit(self, trans: tuple[str, str] | None) -> None:
        if trans is not None and self._on_transition is not None:
            self._on_transition(trans[0], trans[1])

    def allow(self) -> str:
        """Return permit label (``closed`` or ``half_open``) or raise ``CircuitOpenError``."""
        trans = None
        with self._lock:
            now = self._monotonic()
            if self.state == "closed":
                return "closed"
            if self.state == "open":
                base = self.opened_at if self.opened_at is not None else now
                rem = self.cooldown_s - (now - base)
                if rem > 1e-9:
                    raise CircuitOpenError("open", rem)
                trans = self._transition_locked("half_open")
                self.half_open_in_flight = True
                permit = "half_open"
            else:  # half_open: only the single probe holder may proceed
                raise CircuitOpenError("half_open", 0.0)
        self._emit(trans)
        return permit

    def report_success(self, permit: str | None = None) -> None:
        with self._lock:
            self.consecutive_failures = 0
            self.half_open_in_flight = False
            self.opened_at = None
            trans = self._transition_locked("closed")
        self._emit(trans)

    def report_failure(self, exc: BaseException, permit: str | None = None) -> None:
        with self._lock:
            now = self._monotonic()
            trans = None
            if permit == "half_open" or self.state == "half_open":
                # Half-open probe must be a clean HTTP success to close the breaker.
                self.half_open_in_flight = False
                self.consecutive_failures = max(
                    self.consecutive_failures + 1, self.failure_threshold
                )
                self.opened_at = now
                trans = self._transition_locked("open")
            elif counts_for_circuit(exc):
                self.consecutive_failures += 1
                if (
                    self.state == "closed"
                    and self.consecutive_failures >= self.failure_threshold
                ):
                    self.opened_at = now
                    trans = self._transition_locked("open")
            # Non-counted errors (400/403/404/422, generic RuntimeError): neither
            # trip the breaker nor masquerade as a successful model response.
        self._emit(trans)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = self._monotonic()
            rem = 0.0
            if self.state == "open" and self.opened_at is not None:
                rem = max(0.0, self.cooldown_s - (now - self.opened_at))
            return {
                "state": self.state,
                "value": STATE_METRIC_VALUE.get(self.state, 0),
                "consecutive_failures": self.consecutive_failures,
                "failure_threshold": self.failure_threshold,
                "cooldown_s": self.cooldown_s,
                "half_open_in_flight": self.half_open_in_flight,
                "remaining_cooldown_s": round(rem, 3),
            }

    def reset(self) -> None:
        with self._lock:
            self.state = "closed"
            self.consecutive_failures = 0
            self.opened_at = None
            self.half_open_in_flight = False


class LLMResultCache:
    """SQLite-backed TTL result cache for LLM text completions (WAL, short connections).

    Disabled whenever passed as ``None`` to callers, or when ``enabled=False``.
    Thread-safe across worker threads and Reviewer batch threads.
    """

    def __init__(
        self,
        db_path: Path | str = Path(".cache/llm_cache.sqlite"),
        ttl_s: float = 604800.0,
        wall_clock: Callable[[], float] = time.time,
        enabled: bool = True,
    ):
        self.db_path = Path(db_path)
        self.ttl_s = float(ttl_s)
        self._wall_clock = wall_clock
        self.enabled = enabled
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._stats_lock = threading.Lock()
        self.hits = 0
        self.misses = 0
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=10000")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS llm_cache (
                    cache_key TEXT PRIMARY KEY,
                    content TEXT NOT NULL,
                    model TEXT NOT NULL DEFAULT '',
                    usage_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                )
                """
            )
            conn.commit()

    @contextlib.contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        try:
            conn.execute("PRAGMA busy_timeout=10000")
            yield conn
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def make_key(
        *,
        namespace: str,
        model: str,
        messages: list[dict],
        temperature: float,
        max_tokens: int,
        response_format: dict | None,
    ) -> str:
        payload = {
            "v": 1,
            "namespace": namespace,
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_format": response_format,
        }
        blob = json.dumps(
            payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        return hashlib.sha256(blob).hexdigest()

    def get(self, key: str) -> dict | None:
        if not self.enabled:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT content, model, usage_json, created_at, expires_at "
                "FROM llm_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
        now = self._wall_clock()
        if row is None or float(row[4]) <= now:
            with self._stats_lock:
                self.misses += 1
            return None
        with self._stats_lock:
            self.hits += 1
        return {
            "content": row[0],
            "model": row[1],
            "usage": json.loads(row[2] or "{}"),
            "created_at": float(row[3]),
        }

    def put(self, key: str, content: str, usage: dict | None = None, model: str = "") -> None:
        if not self.enabled or not content or not content.strip():
            return
        now = self._wall_clock()
        expires = now + max(self.ttl_s, 1e-3)
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO llm_cache "
                "(cache_key, content, model, usage_json, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (key, content, model, json.dumps(usage or {}), now, expires),
            )

    def prune_expired(self) -> int:
        now = self._wall_clock()
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM llm_cache WHERE expires_at <= ?", (now,))
            return int(cur.rowcount or 0)

    def stats(self) -> dict[str, int | bool]:
        with self._stats_lock:
            return {
                "enabled": self.enabled,
                "hits": self.hits,
                "misses": self.misses,
            }


@dataclass
class LLMCallOutcome:
    content: str | None
    usage: dict | None
    error: Exception | None
    attempts: int  # real HTTP requests sent by this call (0 on cache hit / circuit reject)
    calls: int  # HTTP responses received (0 on failure/cache hit/reject, 1 on response)
    cache_hit: bool = False
    circuit_rejected: bool = False
    circuit_state: str | None = None
    slept_s: float = 0.0
    finish_reason: str | None = None


def _usage_dict(resp: Any) -> dict | None:
    usage = getattr(resp, "usage", None)
    if usage is None:
        return None
    if hasattr(usage, "model_dump"):
        try:
            return usage.model_dump()
        except Exception:
            pass
    if isinstance(usage, dict):
        return dict(usage)
    return {
        "total_tokens": getattr(usage, "total_tokens", 0) or 0,
        "prompt_tokens": getattr(usage, "prompt_tokens", 0) or 0,
        "completion_tokens": getattr(usage, "completion_tokens", 0) or 0,
    }


def _extract_content(resp: Any) -> str | None:
    try:
        return resp.choices[0].message.content
    except Exception:
        return None


def _default_jitter() -> float:
    return random.uniform(0.0, 0.5)


def call_chat_completion(
    client: Any,
    *,
    model: str,
    messages: list[dict],
    temperature: float,
    max_tokens: int,
    response_format: dict | None = None,
    timeout_s: float = 120.0,
    max_retries: int = 2,
    circuit_breaker: CircuitBreaker | None = None,
    cache: LLMResultCache | None = None,
    cache_namespace: str = "default",
    sleep: Callable[[float], None] = time.sleep,
    jitter: Callable[[], float] | None = None,
    on_cache_event: Callable[[str], None] | None = None,
) -> LLMCallOutcome:
    """Execute one logical LLM completion with cache -> circuit -> retry wrapper."""
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if response_format is not None:
        kwargs["response_format"] = response_format

    key = None
    if cache is not None and cache.enabled:
        key = cache.make_key(
            namespace=cache_namespace,
            model=model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
        )
        cached = cache.get(key)
        if cached is not None:
            if on_cache_event is not None:
                on_cache_event("hit")
            return LLMCallOutcome(
                content=cached["content"],
                usage={"total_tokens": 0, "prompt_tokens": 0, "completion_tokens": 0},
                error=None,
                attempts=0,
                calls=0,
                cache_hit=True,
            )
        if on_cache_event is not None:
            on_cache_event("miss")

    max_attempts = max(1, 1 + max(0, int(max_retries)))
    attempts = 0
    slept_total = 0.0
    jfn = jitter or _default_jitter

    for idx in range(max_attempts):
        permit = "closed"
        if circuit_breaker is not None:
            try:
                permit = circuit_breaker.allow()
            except CircuitOpenError as exc:
                return LLMCallOutcome(
                    content=None,
                    usage=None,
                    error=exc,
                    attempts=attempts,
                    calls=0,
                    circuit_rejected=True,
                    circuit_state=exc.state,
                    slept_s=slept_total,
                )
        attempts += 1
        try:
            resp = client.chat.completions.create(**kwargs, timeout=timeout_s)
        except Exception as exc:
            if circuit_breaker is not None:
                circuit_breaker.report_failure(exc, permit)
            if is_retryable_error(exc) and (idx + 1) < max_attempts:
                ra = _retry_after_seconds(exc)
                if ra is not None:
                    delay = min(max(min(2.0**idx, 30.0), ra), 60.0)
                else:
                    delay = min(min(2.0**idx, 30.0) + max(0.0, float(jfn())), 60.0)
                slept_total += delay
                sleep(delay)
                continue
            return LLMCallOutcome(
                content=None,
                usage=None,
                error=exc,
                attempts=attempts,
                calls=0,
                circuit_rejected=False,
                slept_s=slept_total,
            )
        # Any HTTP response from the endpoint proves transport + account are alive
        # (empty content / malformed JSON is a generation-level issue, not an outage).
        if circuit_breaker is not None:
            circuit_breaker.report_success(permit)
        content = _extract_content(resp)
        usage = _usage_dict(resp)
        if key is not None and content and content.strip():
            cache.put(key, content, usage=usage, model=model)
        try:
            finish_reason = getattr(resp.choices[0], "finish_reason", None)
        except Exception:
            finish_reason = None
        return LLMCallOutcome(
            content=content,
            usage=usage,
            error=None,
            attempts=attempts,
            calls=1,
            slept_s=slept_total,
            finish_reason=finish_reason,
        )

    return LLMCallOutcome(  # pragma: no cover - loop always returns
        content=None, usage=None, error=RuntimeError("unreachable"), attempts=attempts, calls=0
    )
