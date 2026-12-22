"""Runtime measurements: thread-pool counts, event-loop lag, memory, the sampler's lifecycle."""

import asyncio
import threading
import time
import unittest
import uuid
from typing import Any
from unittest.mock import MagicMock

from aiohttp.test_utils import TestClient, TestServer
from prometheus_client import REGISTRY

from app.core import metrics
from app.core.background import Cleanup
from app.core.runtime import (
    InstrumentedExecutor,
    LagMonitor,
    RuntimeSampler,
    percentile,
    rss_bytes,
)
from app.main import make_app
from app.websocket.call import Call, CallOptions, _Finished


def sample(name: str, **labels: str) -> float | None:
    return REGISTRY.get_sample_value(name, labels)


class InstrumentedExecutorTest(unittest.TestCase):
    def setUp(self) -> None:
        self.pool = InstrumentedExecutor(2, thread_name_prefix="test")
        self.addCleanup(self.pool.shutdown, wait=True, cancel_futures=True)

    def wait_for(self, expected: tuple[int, int]) -> None:
        deadline = time.monotonic() + 5
        while self.pool.counts() != expected and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertEqual(self.pool.counts(), expected)

    def test_counts_running_and_queued_work(self) -> None:
        release = threading.Event()
        futures = [self.pool.submit(release.wait, 5) for _ in range(5)]
        self.wait_for((2, 3))  # two workers busy, three waiting
        release.set()
        for future in futures:
            future.result(timeout=5)
        self.wait_for((0, 0))

    def test_a_cancelled_future_leaves_the_waiting_count(self) -> None:
        release = threading.Event()
        running = [self.pool.submit(release.wait, 5) for _ in range(2)]
        queued = self.pool.submit(release.wait, 5)
        self.wait_for((2, 1))
        self.assertTrue(queued.cancel())
        self.wait_for((2, 0))
        release.set()
        for future in running:
            future.result(timeout=5)
        self.wait_for((0, 0))

    def test_an_exception_still_frees_the_worker(self) -> None:
        def boom() -> None:
            raise ValueError("expected")

        with self.assertRaises(ValueError):
            self.pool.submit(boom).result(timeout=5)
        self.wait_for((0, 0))

    def test_a_submit_after_shutdown_is_not_counted(self) -> None:
        self.pool.shutdown(wait=True)
        with self.assertRaises(RuntimeError):
            self.pool.submit(time.sleep, 0)
        self.assertEqual(self.pool.counts(), (0, 0))

    def test_reports_its_size(self) -> None:
        self.assertEqual(self.pool.max_workers, 2)


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class LagMonitorTest(unittest.TestCase):
    def test_no_samples_means_no_stats(self) -> None:
        self.assertIsNone(LagMonitor().stats())

    def test_percentiles_over_the_window(self) -> None:
        monitor = LagMonitor(clock=FakeClock())
        for ms in range(1, 101):
            monitor.record(ms / 1000)
        stats = monitor.stats()
        assert stats is not None
        self.assertAlmostEqual(stats["p50"], 0.050)
        self.assertAlmostEqual(stats["p95"], 0.095)
        self.assertAlmostEqual(stats["p99"], 0.099)
        self.assertAlmostEqual(stats["max"], 0.100)

    def test_old_samples_leave_the_window(self) -> None:
        clock = FakeClock()
        monitor = LagMonitor(window_s=60, clock=clock)
        monitor.record(2.0)  # a long stall, long ago
        clock.now += 61
        monitor.record(0.001)
        stats = monitor.stats()
        assert stats is not None
        self.assertEqual(stats["max"], 0.001)

    def test_a_stall_with_no_newer_sample_ages_out_of_stats(self) -> None:
        clock = FakeClock()
        monitor = LagMonitor(window_s=60, clock=clock)
        monitor.record(2.0)
        clock.now += 61
        self.assertIsNone(monitor.stats())

    def test_each_sample_feeds_the_histogram(self) -> None:
        before = sample("runtime_event_loop_lag_seconds_count") or 0
        LagMonitor().record(0.002)
        self.assertEqual(sample("runtime_event_loop_lag_seconds_count"), before + 1)

    def test_detects_a_blocked_loop(self) -> None:
        async def scenario() -> dict[str, float] | None:
            monitor = LagMonitor(interval_s=0.02)
            task = asyncio.create_task(monitor.run())
            await asyncio.sleep(0.1)
            time.sleep(0.3)  # noqa: ASYNC251 - blocking the loop on purpose
            await asyncio.sleep(0.1)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            return monitor.stats()

        stats = asyncio.run(scenario())
        assert stats is not None
        self.assertGreaterEqual(stats["max"], 0.25)
        self.assertLess(stats["p50"], 0.25)  # most timers were on time

    def test_percentile_is_nearest_rank(self) -> None:
        self.assertEqual(percentile([1.0], 0.99), 1.0)
        self.assertEqual(percentile([1.0, 2.0, 3.0, 4.0], 0.5), 2.0)
        self.assertEqual(percentile([1.0, 2.0, 3.0, 4.0], 0.95), 4.0)


class RssTest(unittest.TestCase):
    def test_reads_this_process(self) -> None:
        value = rss_bytes()
        assert value is not None  # Linux and Windows are supported; CI runs both
        self.assertGreater(value, 1_000_000)


class RuntimeSamplerTest(unittest.IsolatedAsyncioTestCase):
    async def test_sets_every_gauge(self) -> None:
        lag = LagMonitor(clock=FakeClock())
        lag.record(0.004)
        sampler = RuntimeSampler(
            pools={"provider": lambda: (3, 7, 64), "translation": lambda: (1, 0, 4)},
            cleanup_count=lambda: 2,
            rss=lambda: 123_456_789,
            lag=lag,
        )
        snapshot = sampler.sample()
        self.assertEqual(sample("runtime_rss_bytes"), 123_456_789)
        self.assertEqual(sample("runtime_pool_tasks", pool="provider", state="active"), 3)
        self.assertEqual(sample("runtime_pool_tasks", pool="provider", state="waiting"), 7)
        self.assertEqual(sample("runtime_pool_workers", pool="provider"), 64)
        self.assertAlmostEqual(sample("runtime_pool_utilization", pool="provider") or 0, 3 / 64)
        self.assertEqual(sample("runtime_pool_tasks", pool="translation", state="active"), 1)
        self.assertEqual(sample("runtime_cleanup_tasks"), 2)
        self.assertEqual(sample("runtime_event_loop_lag_window_seconds", stat="max"), 0.004)
        self.assertEqual(sample("runtime_threads"), threading.active_count())
        self.assertGreaterEqual(sample("runtime_asyncio_tasks") or 0, 1)
        for name in ("rss", "threads", "tasks", "pools", "cleanup"):
            self.assertEqual(sample("runtime_measurement_available", measurement=name), 1)
        self.assertEqual(snapshot["pools"]["provider"]["waiting"], 7)
        self.assertIs(sampler.last, snapshot)

    async def test_a_failing_measurement_is_marked_and_the_rest_still_run(self) -> None:
        def broken() -> int:
            raise OSError("no memory figure here")

        before = sample("runtime_sampler_errors_total", measurement="rss") or 0
        sampler = RuntimeSampler(pools={"provider": lambda: (5, 0, 64)}, rss=broken)
        with self.assertLogs("app.core.runtime", "WARNING"):
            snapshot = sampler.sample()
        self.assertIsNone(snapshot["rss_bytes"])
        self.assertEqual(sample("runtime_measurement_available", measurement="rss"), 0)
        self.assertEqual(sample("runtime_sampler_errors_total", measurement="rss"), before + 1)
        self.assertEqual(sample("runtime_pool_tasks", pool="provider", state="active"), 5)
        self.assertEqual(sample("runtime_measurement_available", measurement="threads"), 1)

    async def test_an_unsupported_measurement_is_unavailable_not_an_error(self) -> None:
        before = sample("runtime_sampler_errors_total", measurement="rss") or 0
        RuntimeSampler(rss=lambda: None).sample()
        self.assertEqual(sample("runtime_measurement_available", measurement="rss"), 0)
        self.assertEqual(sample("runtime_sampler_errors_total", measurement="rss") or 0, before)

    async def test_a_broken_pool_reader_does_not_stop_the_sample(self) -> None:
        def broken() -> tuple[int, int, int]:
            raise RuntimeError("pool gone")

        sampler = RuntimeSampler(pools={"provider": broken}, rss=lambda: 1)
        with self.assertLogs("app.core.runtime", "WARNING"):
            snapshot = sampler.sample()
        self.assertEqual(snapshot["pools"], {})
        self.assertEqual(sample("runtime_measurement_available", measurement="pools"), 0)
        self.assertEqual(sample("runtime_rss_bytes"), 1)

    async def test_start_is_idempotent_and_stop_ends_every_task(self) -> None:
        sampler = RuntimeSampler(lag=LagMonitor(interval_s=0.01), interval_s=0.01)
        await sampler.start()
        first = list(sampler._tasks)
        await sampler.start()
        self.assertEqual(sampler._tasks, first)
        await asyncio.sleep(0.05)
        self.assertTrue(sampler.running)
        await sampler.stop()
        self.assertFalse(sampler.running)
        self.assertTrue(all(task.done() for task in first))
        names = {task.get_name() for task in asyncio.all_tasks()}
        self.assertFalse({"runtime-lag", "runtime-sampler"} & names)

    async def test_stop_without_start(self) -> None:
        await RuntimeSampler().stop()

    async def test_a_crashed_lag_monitor_is_marked_unavailable(self) -> None:
        class Broken(LagMonitor):
            async def run(self) -> None:
                raise RuntimeError("timer broke")

        before = sample("runtime_sampler_errors_total", measurement="loop_lag") or 0
        sampler = RuntimeSampler(lag=Broken(), interval_s=0.01)
        with self.assertLogs("app.core.runtime", "ERROR"):
            await sampler.start()
            await asyncio.sleep(0.03)
        self.assertEqual(sample("runtime_measurement_available", measurement="loop_lag"), 0)
        self.assertEqual(sample("runtime_sampler_errors_total", measurement="loop_lag"), before + 1)
        self.assertTrue(sampler.running)  # the sampler itself carries on
        await sampler.stop()

    async def test_restart_after_stop(self) -> None:
        sampler = RuntimeSampler(lag=LagMonitor(interval_s=0.01), interval_s=0.01)
        await sampler.start()
        await sampler.stop()
        await sampler.start()
        self.assertTrue(sampler.running)
        await sampler.stop()


class AppLifecycleTest(unittest.IsolatedAsyncioTestCase):
    async def test_the_app_samples_while_running_and_stops_at_shutdown(self) -> None:
        client = TestClient(TestServer(make_app()))
        await client.start_server()
        try:
            names = {task.get_name() for task in asyncio.all_tasks()}
            self.assertIn("runtime-sampler", names)
            self.assertIn("runtime-lag", names)
            executor = asyncio.get_running_loop()._default_executor  # type: ignore[attr-defined]
            self.assertIsInstance(executor, InstrumentedExecutor)
            await asyncio.to_thread(lambda: None)
            self.assertIsNotNone(sample("runtime_pool_workers", pool="provider"))
        finally:
            await client.close()
        names = {task.get_name() for task in asyncio.all_tasks()}
        self.assertFalse({"runtime-lag", "runtime-sampler"} & names)


class MetricNamesTest(unittest.TestCase):
    """Dashboards and alerts depend on these names; new metrics only add to them."""

    # Every metric before the runtime measurements were added (Phase 7A).
    EXISTING = (
        "call_events_total", "circuit_open", "exotel_hangups_total", "http_request_seconds",
        "http_requests_total", "llm_purpose_seconds", "llm_purpose_tokens_total",
        "llm_request_seconds", "llm_requests_total", "llm_tokens_total",
        "metrics_dropped_minutes_total", "metrics_last_save_timestamp_seconds",
        "metrics_save_failures_total", "metrics_unsaved_minutes",
        "metrics_worker_restarts_total", "phone_calls_active", "phone_calls_total",
        "reply_first_audio_seconds", "reply_wait_seconds", "stt_connects_total",
        "stt_latency_seconds", "stt_reconnects_total", "stt_sessions_active",
        "suggestion_seconds", "suggestions_total", "translation_seconds", "translations_total",
        "tts_first_audio_seconds", "tts_requests_total", "ws_closes_total", "ws_connections",
        "ws_messages_total", "ws_rejected_total",
    )  # fmt: skip
    NEW = (
        "runtime_event_loop_lag_seconds",
        "runtime_event_loop_lag_window_seconds",
        "runtime_pool_tasks",
        "runtime_pool_workers",
        "runtime_pool_utilization",
        "runtime_rss_bytes",
        "runtime_threads",
        "runtime_asyncio_tasks",
        "runtime_cleanup_tasks",
        "runtime_history_saves_active",
        "runtime_measurement_available",
        "runtime_sampler_errors_total",
    )

    def registered(self) -> set[str]:
        names = set()
        for family in REGISTRY.collect():
            names.add(family.name)
            names.update(s.name for s in family.samples)
        return names

    def test_existing_names_are_still_registered(self) -> None:
        names = self.registered()
        for name in self.EXISTING:
            self.assertTrue(
                name in names or name.removesuffix("_total") in names, f"{name} missing"
            )

    def test_new_names_are_registered(self) -> None:
        names = self.registered()
        for name in self.NEW:
            self.assertTrue(
                name in names or name.removesuffix("_total") in names, f"{name} missing"
            )

    def test_new_labels_come_only_from_fixed_sets(self) -> None:
        allowed = {
            "pool": set(metrics.RUNTIME_POOLS),
            "state": set(metrics.POOL_STATES),
            "stat": set(metrics.LAG_STATS),
            "measurement": set(metrics.RUNTIME_MEASUREMENTS),
        }
        RuntimeSampler(pools={"provider": lambda: (0, 0, 1)}, rss=lambda: 1).sample()
        for family in REGISTRY.collect():
            if not family.name.startswith("runtime_"):
                continue
            for s in family.samples:
                for label, value in s.labels.items():
                    if label == "le":
                        continue  # histogram buckets
                    self.assertIn(label, allowed, f"{family.name} has label {label}")
                    self.assertIn(value, allowed[label], f"{family.name} {label}={value}")


class HistorySaveGaugeTest(unittest.IsolatedAsyncioTestCase):
    def call(self, history: Any) -> Call:
        ws = MagicMock()
        ws.closed = True
        return Call(ws, CallOptions(user_id=uuid.uuid4(), history=history), abort=lambda: None)

    def finished(self) -> _Finished:
        return _Finished(1, time.time(), [{"who": "caller", "text": "hello"}], "talk")

    async def test_counts_a_save_while_it_runs(self) -> None:
        seen: list[float | None] = []
        saved = uuid.uuid4()

        class History:
            async def save(self, _user: uuid.UUID, _call: Any) -> uuid.UUID:
                seen.append(sample("runtime_history_saves_active"))
                return saved

        before = sample("runtime_history_saves_active") or 0
        result = await self.call(History())._save(self.finished(), {})
        self.assertEqual(result, saved)
        self.assertEqual(seen, [before + 1])
        self.assertEqual(sample("runtime_history_saves_active"), before)

    async def test_a_failed_save_is_no_longer_counted(self) -> None:
        class History:
            async def save(self, _user: uuid.UUID, _call: Any) -> uuid.UUID:
                raise ConnectionError("database gone")

        before = sample("runtime_history_saves_active") or 0
        with self.assertLogs("app.websocket.call", "ERROR"):
            result = await self.call(History())._save(self.finished(), {})
        self.assertIsNone(result)
        self.assertEqual(sample("runtime_history_saves_active"), before)


class CleanupCountTest(unittest.IsolatedAsyncioTestCase):
    async def test_counts_unfinished_work(self) -> None:
        cleanup = Cleanup()
        release = asyncio.Event()

        async def work() -> None:
            await release.wait()

        waiter = asyncio.create_task(cleanup.run(work()))
        await asyncio.sleep(0)
        self.assertEqual(cleanup.count, 1)
        release.set()
        await waiter
        await asyncio.sleep(0)
        self.assertEqual(cleanup.count, 0)


if __name__ == "__main__":
    unittest.main()
