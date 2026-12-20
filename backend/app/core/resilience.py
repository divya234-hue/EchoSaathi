"""Backoff and a circuit breaker for provider calls."""

import random
import threading
import time
from collections.abc import Callable

from app.core import metrics


def backoff(attempt: int, base: float = 0.25, cap: float = 8.0) -> float:
    """Exponential delay with jitter: attempt 0 waits between base/2 and base."""
    delay = min(cap, base * 2**attempt)
    return delay / 2 + random.random() * delay / 2  # noqa: S311  (timing, not security)


class CircuitBreaker:
    """Stops calling a provider that keeps failing, then lets one call test it.

    Thread-safe, because provider calls run in worker threads.
    """

    def __init__(
        self,
        name: str,
        threshold: int = 5,
        cooldown_s: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name, self._threshold, self._cooldown, self._clock = name, threshold, cooldown_s, clock
        self._lock = threading.Lock()
        self._failures = 0
        self._opened_at: float | None = None

    @property
    def is_open(self) -> bool:
        return self._opened_at is not None

    def allow(self) -> bool:
        with self._lock:
            if self._opened_at is None:
                return True
            if self._clock() - self._opened_at < self._cooldown:
                return False
            # Restart the cooldown so only this one caller gets through.
            self._opened_at = self._clock()
            return True

    def success(self) -> None:
        with self._lock:
            self._failures, self._opened_at = 0, None
        metrics.circuit_open.labels(self.name).set(0)

    def failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._failures < self._threshold:
                return
            self._opened_at = self._clock()
        metrics.circuit_open.labels(self.name).set(1)
