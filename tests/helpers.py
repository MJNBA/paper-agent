"""Test helpers: fake clock and mock HTTP transport factory."""

import httpx


class FakeClock:
    """Deterministic clock: sleep advances virtual time and records durations."""

    def __init__(self):
        self.t = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


def make_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))