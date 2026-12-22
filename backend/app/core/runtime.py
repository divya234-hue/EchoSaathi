"""Runtime health: event-loop lag, thread pools, memory, threads and background work.

Measured on the event loop at a low rate (a timer every 250 ms, a sample every
second). Each sample is a handful of counters and one system call, so it never
holds the loop long enough to delay audio. A measurement that fails is counted and
marked unavailable; it never stops the others or the server.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from app.core import metrics

log = logging.getLogger(__name__)

LAG_INTERVAL_S = 0.25
SAMPLE_INTERVAL_S = 1.0
LAG_WINDOW_S = 60.0


class InstrumentedExecutor(ThreadPoolExecutor):
    """A thread pool that knows how much of its work is running and how much waits."""

    def __init__(self, max_workers: int, thread_name_prefix: str = "") -> None:
        super().__init__(max_workers, thread_name_prefix=thread_name_prefix)
        self.max_workers = max_workers
        self._count_lock = threading.Lock()
        self._active = 0
        self._waiting = 0

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future[Any]:
        def run() -> Any:
            with self._count_lock:
                self._waiting -= 1
                self._active += 1
            try:
                return fn(*args, **kwargs)
            finally:
                with self._count_lock:
                    self._active -= 1

        with self._count_lock:
            self._waiting += 1
        try:
            future = super().submit(run)
        except BaseException:
            with self._count_lock:
                self._waiting -= 1
            raise
        future.add_done_callback(self._dropped)
        return future

    def _dropped(self, future: Future[Any]) -> None:
        # Cancelled means it never started (a running future cannot be cancelled),
        # so `run` never took it off the waiting count.
        if future.cancelled():
            with self._count_lock:
                self._waiting -= 1

    def counts(self) -> tuple[int, int]:
        """(active, waiting)."""
        with self._count_lock:
            return self._active, self._waiting


class LagMonitor:
    """How late a repeating timer fires. A late timer means the loop was busy."""

    def __init__(
        self,
        interval_s: float = LAG_INTERVAL_S,
        window_s: float = LAG_WINDOW_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.interval_s = interval_s
        self.window_s = window_s
        self._clock = clock
        self._samples: deque[tuple[float, float]] = deque()

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            started = loop.time()
            await asyncio.sleep(self.interval_s)
            self.record(max(0.0, loop.time() - started - self.interval_s))

    def record(self, lag_s: float) -> None:
        now = self._clock()
        self._samples.append((now, lag_s))
        metrics.loop_lag.observe(lag_s)
        while self._samples and self._samples[0][0] < now - self.window_s:
            self._samples.popleft()

    def stats(self) -> dict[str, float] | None:
        """p50, p95, p99 and max over the window, in seconds; None before any sample."""
        now = self._clock()
        values = sorted(lag for at, lag in self._samples if at >= now - self.window_s)
        if not values:
            return None
        return {
            "p50": percentile(values, 0.50),
            "p95": percentile(values, 0.95),
            "p99": percentile(values, 0.99),
            "max": values[-1],
        }


def percentile(ordered: list[float], q: float) -> float:
    """Nearest-rank percentile of an already sorted, non-empty list."""
    index = min(len(ordered) - 1, max(0, int(q * len(ordered) + 0.999999) - 1))
    return ordered[index]


def rss_bytes() -> int | None:
    """Resident memory of this process, or None where it cannot be read cheaply."""
    if sys.platform.startswith("linux"):
        with open("/proc/self/statm", encoding="ascii") as handle:
            pages = int(handle.read().split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE")
    if sys.platform == "win32":
        return _windows_working_set()
    return None


def _windows_working_set() -> int | None:
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    counters = Counters()
    counters.cb = ctypes.sizeof(Counters)
    kernel32 = ctypes.WinDLL("kernel32")
    psapi = ctypes.WinDLL("psapi")
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    ok = psapi.GetProcessMemoryInfo(
        kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
    )
    return int(counters.WorkingSetSize) if ok else None


PoolReader = Callable[[], tuple[int, int, int]]  # (active, waiting, max workers)


class RuntimeSampler:
    """Runs the lag monitor and a once-a-second sample; stopped at shutdown."""

    def __init__(
        self,
        pools: dict[str, PoolReader] | None = None,
        cleanup_count: Callable[[], int] | None = None,
        rss: Callable[[], int | None] = rss_bytes,
        lag: LagMonitor | None = None,
        interval_s: float = SAMPLE_INTERVAL_S,
    ) -> None:
        self.pools = pools or {}
        self.cleanup_count = cleanup_count
        self.rss = rss
        self.lag = lag or LagMonitor()
        self.interval_s = interval_s
        self._tasks: list[asyncio.Task[None]] = []
        self.last: dict[str, Any] = {}

    @property
    def running(self) -> bool:
        return any(not task.done() for task in self._tasks)

    async def start(self) -> None:
        if self.running:
            return
        self._tasks = [
            asyncio.create_task(self._guard("loop_lag", self.lag.run), name="runtime-lag"),
            asyncio.create_task(self._loop(), name="runtime-sampler"),
        ]

    async def stop(self) -> None:
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _guard(self, name: str, work: Callable[[], Any]) -> None:
        """Keep a crashed monitor from crashing anything else; mark it unavailable."""
        try:
            metrics.runtime_available.labels(name).set(1)
            await work()
        except asyncio.CancelledError:
            raise
        except Exception:
            metrics.runtime_errors.labels(name).inc()
            metrics.runtime_available.labels(name).set(0)
            log.exception("runtime.monitor_failed", extra={"measurement": name})

    async def _loop(self) -> None:
        while True:
            self.sample()
            await asyncio.sleep(self.interval_s)

    def _measure(self, name: str, work: Callable[[], Any]) -> Any:
        try:
            value = work()
        except Exception:
            metrics.runtime_errors.labels(name).inc()
            metrics.runtime_available.labels(name).set(0)
            log.warning("runtime.measurement_failed", extra={"measurement": name})
            return None
        metrics.runtime_available.labels(name).set(0 if value is None else 1)
        return value

    def sample(self) -> dict[str, Any]:
        """Read everything once and set the gauges. Never raises."""
        snapshot: dict[str, Any] = {}
        stats = self.lag.stats()
        if stats is not None:
            for stat, value in stats.items():
                metrics.loop_lag_window.labels(stat).set(value)
        snapshot["loop_lag"] = stats
        rss = self._measure("rss", self.rss)
        if rss is not None:
            metrics.rss_bytes.set(rss)
        snapshot["rss_bytes"] = rss
        count = self._measure("threads", threading.active_count)
        if count is not None:
            metrics.threads.set(count)
        snapshot["threads"] = count
        tasks = self._measure("tasks", lambda: len(asyncio.all_tasks()))
        if tasks is not None:
            metrics.asyncio_tasks.set(tasks)
        snapshot["asyncio_tasks"] = tasks
        snapshot["pools"] = self._measure("pools", self._pools) or {}
        if self.cleanup_count is not None:
            cleanup = self._measure("cleanup", self.cleanup_count)
            if cleanup is not None:
                metrics.cleanup_tasks.set(cleanup)
            snapshot["cleanup_tasks"] = cleanup
        self.last = snapshot
        return snapshot

    def _pools(self) -> dict[str, dict[str, int]]:
        out = {}
        for name, read in self.pools.items():
            active, waiting, workers = read()
            metrics.pool_tasks.labels(name, "active").set(active)
            metrics.pool_tasks.labels(name, "waiting").set(waiting)
            metrics.pool_workers.labels(name).set(workers)
            metrics.pool_utilization.labels(name).set(active / workers if workers else 0)
            out[name] = {"active": active, "waiting": waiting, "workers": workers}
        return out
