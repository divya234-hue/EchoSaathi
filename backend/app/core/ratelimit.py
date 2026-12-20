"""In-process sliding-window rate limiter.

The app runs as one process because live calls hold sockets and audio in memory,
so counters in that process are exact. Running several processes would need a
shared store here, and shared call state first.
"""

import math
import time
from collections import OrderedDict, deque
from collections.abc import Callable

from app.core.errors import RateLimited

MAX_KEYS = 20_000


class RateLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()

    def check(self, key: str, limit: int, window_s: float) -> None:
        """Count one attempt, or raise `RateLimited` without counting it."""
        now = self._clock()
        hits = self._hits.setdefault(key, deque())
        self._hits.move_to_end(key)
        while hits and hits[0] <= now - window_s:
            hits.popleft()
        if len(hits) >= limit:
            raise RateLimited(max(1, math.ceil(hits[0] + window_s - now)))
        hits.append(now)
        while len(self._hits) > MAX_KEYS:
            self._hits.popitem(last=False)


class TokenBucket:
    """Allows bursts up to `capacity`, then `rate` per second. For one connection."""

    def __init__(
        self, rate: float, capacity: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._rate, self._capacity, self._clock = rate, capacity, clock
        self._tokens, self._at = capacity, clock()

    def take(self) -> bool:
        now = self._clock()
        self._tokens = min(self._capacity, self._tokens + (now - self._at) * self._rate)
        self._at = now
        if self._tokens < 1:
            return False
        self._tokens -= 1
        return True
