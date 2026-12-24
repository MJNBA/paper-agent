"""Cross-thread, cross-task per-host request pacing with slot reservation.

Per-instance ``_last_request`` guards in searchers/downloaders do NOT prevent two
concurrent survey tasks from bursting past arXiv's 3s polite interval at the same
instant. ``HostRateLimiter`` reserves future time slots atomically under a lock so
concurrent threads are serialized per hostname. Sleeping happens outside the lock.
"""

from __future__ import annotations

import threading
import time
from typing import Callable


class HostRateLimiter:
    def __init__(
        self,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self._sleep = sleep
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._next_slot: dict[str, float] = {}

    def acquire(self, host: str | None, interval_s: float) -> float:
        """Reserve the next allowed slot for ``host``; sleep until it is due.

        Returns the reserved slot timestamp (monotonic domain). ``interval_s <= 0``
        or empty host is a no-op returning current monotonic time.
        """
        if interval_s <= 0 or not host:
            return self._monotonic()
        key = host.lower()
        with self._lock:
            now = self._monotonic()
            slot = max(now, self._next_slot.get(key, now))
            self._next_slot[key] = slot + interval_s
        delay = slot - self._monotonic()
        if delay > 0:
            self._sleep(delay)
        return slot

    def reset(self) -> None:
        with self._lock:
            self._next_slot.clear()
