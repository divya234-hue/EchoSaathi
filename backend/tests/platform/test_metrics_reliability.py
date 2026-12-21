"""The metrics history when things go wrong: hangs, crashes, outages and shutdowns.

Each test here guards a finding of the Phase 2 production-readiness audit.
"""

import asyncio
import re
import unittest
from unittest.mock import patch

from prometheus_client import REGISTRY
from sqlalchemy import func, insert, select

from app.core import telemetry
from app.core.telemetry import SERIES, TelemetryStore, record
from app.db.models import Base, Role, User, metric_flushes, metric_minutes
from app.services import metrics as history_module
from app.services.metrics import MetricsHistory, MetricsUnavailable, restart_delay
from tests.platform.base import (
    AppTest,
    empty_tables,
    private_database_name,
    private_database_url,
)
from tests.platform.test_metrics_history import START, HistoryTest, empty_row


def sample(name: str, labels: dict[str, str] | None = None) -> float:
    return REGISTRY.get_sample_value(name, labels or {}) or 0.0


def fill_outage(store: TelemetryStore, clock, minutes: int) -> None:
    """Every series and dimension pair, for `minutes` minutes, none of it saved."""
    for _ in range(minutes):
        for name, spec in SERIES.items():
            for a in spec.a or ("",):
                for b in spec.b or ("",):
                    store.add(name, spec.kind, a, b, 100)
        clock.advance(1)


class Hang:
    """A database write that does not return until released."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.entered = asyncio.Event()

    async def __call__(self, *_args) -> None:
        self.entered.set()
        await self.release.wait()


class TimeLimitTest(HistoryTest):
    async def test_sampling_continues_while_a_save_hangs(self):
        record("reply_wait", 10)
        self.clock.now = (START + 3) * 60 + 59.9  # the next tick is 100 ms away
        hang = Hang()
        with (
            patch.object(history_module, "TICK_OFFSET_S", 0),
            patch.object(history_module, "SAVE_CHUNK_TIMEOUT_S", 60),
            patch.object(history_module, "SHUTDOWN_SAVE_TIMEOUT_S", 1),
            patch.object(self.history, "_write", hang),
        ):
            await self.history.start()
            async with asyncio.timeout(5):
                await hang.entered.wait()  # the saver is stuck in the database
            for _ in range(3):
                self.clock.advance(1)
                await asyncio.sleep(0.25)
            sampled = {
                m.minute - START for m in self.store.measurements() if m.name == "pages_open"
            }
            self.assertTrue({4, 5, 6} <= sampled, sampled)
            # The saver closed through START + 1 before it hung; the sampler went on.
            self.assertEqual(self.store.closed_through, START + 3)
            hang.release.set()
            await self.history.stop()

    async def test_a_save_that_hangs_times_out_and_is_retried(self):
        record("reply_wait", 10)
        self.clock.advance(3)
        hang = Hang()
        with (
            patch.object(history_module, "SAVE_CHUNK_TIMEOUT_S", 0.2),
            patch.object(self.history, "_write", hang),
            self.assertRaises(TimeoutError),
        ):
            await self.history.save(self.store.minute_now() - 2)
        self.assertFalse(self.history.lock.locked())
        self.assertEqual(len(self.store.unsaved(["reply_wait"], 0)), 1)
        self.assertEqual(await self.history.save(self.store.minute_now() - 2), 1)
        self.assertEqual(await self.total("reply_wait"), 1)

    async def test_a_read_never_waits_indefinitely(self):
        await self.history.lock.acquire()  # as a save stuck in the database would
        try:
            with (
                patch.object(history_module, "READ_TIMEOUT_S", 0.2),
                self.assertLogs("app.services.metrics", "WARNING") as logs,
                self.assertRaises(MetricsUnavailable),
            ):
                async with asyncio.timeout(2):
                    await self.history.overview("1h")
        finally:
            self.history.lock.release()
        self.assertIn("metrics.read_timed_out", "\n".join(logs.output))

    async def test_reads_go_ahead_between_the_chunks_of_a_catch_up(self):
        for _ in range(75):
            record("reply_wait", 10)
            self.clock.advance(1)
        write = self.history._write
        reads_during_save = []

        async def slow_write(database, chunk):
            await write(database, chunk)
            await asyncio.sleep(0.05)

        async def reader():
            while not saving.done():
                await self.history.overview("1h")
                reads_during_save.append(saving.done())
                await asyncio.sleep(0.01)

        with patch.object(self.history, "_write", slow_write):
            saving = asyncio.create_task(self.history.save(self.store.minute_now() - 2))
            await asyncio.gather(saving, reader())
        self.assertGreater(reads_during_save.count(False), 0)
        self.assertEqual(await self.total("reply_wait"), 73)


class SupervisionTest(HistoryTest):
    async def test_a_failed_task_is_logged_counted_and_restarted(self):
        before = sample("metrics_worker_restarts_total", {"worker": "sampler"})
        real = self.history.sample_gauges
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("an unexpected bug")
            real()

        self.clock.now = START * 60 + 59.95
        with (
            patch.object(history_module, "RESTART_FIRST_DELAY_S", 0.01),
            patch.object(history_module, "TICK_OFFSET_S", 0),
            patch.object(self.history, "sample_gauges", flaky),
            self.assertLogs("app.services.metrics", "ERROR") as logs,
        ):
            await self.history.start()
            async with asyncio.timeout(5):
                while len(calls) < 3:
                    await asyncio.sleep(0.01)
            self.assertTrue(self.history.running)
            await self.history.stop()
        failure = next(r for r in logs.records if r.getMessage() == "metrics.worker_failed")
        self.assertEqual((failure.worker, failure.error), ("sampler", "RuntimeError"))
        self.assertIsNotNone(failure.exc_info)
        self.assertEqual(sample("metrics_worker_restarts_total", {"worker": "sampler"}), before + 1)

    def test_restarts_back_off_up_to_a_minute(self):
        delays = [restart_delay(n) for n in (1, 2, 3, 4, 7, 8, 100, 10_000)]
        self.assertEqual(delays[:5], [1, 2, 4, 8, 60])
        self.assertTrue(all(d == 60 for d in delays[5:]))

    async def test_starting_twice_runs_one_set_of_tasks(self):
        await self.history.start()
        tasks = list(self.history._tasks)
        await self.history.start()
        self.assertEqual(self.history._tasks, tasks)
        self.assertEqual(len(tasks), 2)  # sampler and saver
        await self.history.stop()
        self.assertTrue(all(task.done() for task in tasks))
        self.assertFalse(self.history.running)

    async def test_it_can_be_stopped_and_started_again(self):
        for _ in range(3):
            await self.history.start()
            record("reply_wait", 10)
            await self.history.stop()
            self.assertFalse(self.history.running)
            self.store.set_persistent(True)
        self.assertEqual(await self.total("reply_wait"), 3)

    async def test_without_a_database_only_the_sampler_runs(self):
        history = MetricsHistory(None, 14, store=lambda: self.store)
        await history.start()
        self.assertEqual(len(history._tasks), 1)
        await history.stop()


class ObservabilityTest(HistoryTest):
    async def test_unsaved_minutes_are_reported_as_they_change(self):
        record("reply_wait", 10)
        self.clock.advance(1)
        record("reply_wait", 10)
        self.assertEqual(sample("metrics_unsaved_minutes"), 2)
        self.clock.advance(3)
        await self.history.save(self.store.minute_now() - 2)
        self.assertEqual(sample("metrics_unsaved_minutes"), 0)
        self.assertGreater(sample("metrics_last_save_timestamp_seconds"), 0)

    async def test_dropped_minutes_are_counted(self):
        before = sample("metrics_dropped_minutes_total")
        store = TelemetryStore(
            clock=self.clock, keep_minutes=10, max_pending_minutes=30, persistent=True
        )
        with self.assertLogs("app.core.telemetry", "WARNING"):
            for _ in range(50):
                store.add("reply_wait", "timing", "", "", 10)
                self.clock.advance(1)
        self.assertEqual(sample("metrics_dropped_minutes_total"), before + store.dropped_minutes)
        self.assertEqual(store.dropped_minutes, 20)
        self.assertEqual(sample("metrics_unsaved_minutes"), 30)

    async def test_failed_saves_are_counted_and_logged_with_the_backlog(self):
        before = sample("metrics_save_failures_total", {"stage": "save"})
        record("reply_wait", 10)
        self.clock.advance(3)

        def down():
            raise OSError("connection refused")

        with (
            patch.object(self.database, "session", down),
            self.assertLogs("app.services.metrics", "WARNING") as logs,
        ):
            await self.history._guarded(
                lambda: self.history.save(self.store.minute_now() - 2), "save"
            )
        self.assertEqual(sample("metrics_save_failures_total", {"stage": "save"}), before + 1)
        [entry] = [r for r in logs.records if r.getMessage() == "metrics.save_failed"]
        self.assertEqual((entry.error, entry.unsaved_minutes), ("OSError", 1))

    async def test_a_failed_shutdown_save_says_how_much_was_lost(self):
        before = sample("metrics_save_failures_total", {"stage": "shutdown"})
        await self.history.start()
        record("reply_wait", 10)

        def down():
            raise OSError("connection refused")

        with (
            patch.object(self.database, "session", down),
            self.assertLogs("app.services.metrics", "ERROR") as logs,
        ):
            await self.history.stop()
        [entry] = [r for r in logs.records if r.getMessage() == "metrics.shutdown_save_failed"]
        self.assertGreaterEqual(entry.unsaved_minutes, 1)
        self.assertEqual(sample("metrics_save_failures_total", {"stage": "shutdown"}), before + 1)

    def test_the_new_series_have_fixed_labels_only(self):
        for name, labels in (
            ("metrics_save_failures_total", {"stage": "save"}),
            ("metrics_worker_restarts_total", {"worker": "sampler"}),
        ):
            for metric in REGISTRY.collect():
                for s in metric.samples:
                    if s.name == name:
                        self.assertEqual(set(s.labels), set(labels))
                        self.assertRegex(next(iter(s.labels.values())), r"^[a-z]+$")


class EventLoopTest(HistoryTest):
    # Audio reaches the server in 100 ms frames. A pause under half a frame delays no
    # frame past the next one. Before the fix, this read paused the loop for 486 ms;
    # after it, about 25 ms on the development machine. Measured with asyncio's debug
    # mode off, as in production: the test runner turns it on, and it alone adds ~30 ms.
    MAX_STALL_S = 0.05

    async def test_an_admin_read_after_a_long_outage_leaves_the_loop_free(self):
        with self.assertLogs("app.core.telemetry", "WARNING"):  # the oldest are dropped
            fill_outage(self.store, self.clock, 12 * 60 + 30)
        self.history.sample_tick()  # what the sampler does each minute, saved or not
        self.assertGreater(len(self.store.measurements()), 80_000)
        loop = asyncio.get_running_loop()
        debug = loop.get_debug()
        loop.set_debug(False)
        self.addCleanup(loop.set_debug, debug)
        for read in (
            lambda: self.history.overview("24h"),
            lambda: self.history.series("llm_latency", "24h"),
        ):
            worst, done = 0.0, False

            async def heartbeat():
                nonlocal worst
                while not done:
                    started = loop.time()
                    await asyncio.sleep(0.002)
                    worst = max(worst, loop.time() - started - 0.002)

            beat = asyncio.create_task(heartbeat())
            await read()
            done = True
            await beat
            self.assertLess(worst, self.MAX_STALL_S)


class IsolationTest(unittest.TestCase):
    def test_postgres_runs_use_a_database_of_their_own(self):
        shared = "postgresql://owner:pw@db.example:5433/shared"
        name = private_database_name()
        self.assertRegex(name, r"^echosaathi_test_\d+_[0-9a-f]{8}$")
        self.assertNotEqual(name, private_database_name())
        private = private_database_url(shared, name)
        self.assertEqual(
            private, f"postgresql+asyncpg://owner:pw@db.example:5433/{name}"
        )  # same server and credentials, never the shared database
        self.assertNotIn("/shared", private)
        self.assertTrue(re.fullmatch(r"[a-z0-9_]+", name))  # safe in CREATE DATABASE


class LeakTest(AppTest):
    async def test_what_one_test_leaves_the_next_cannot_see(self):
        """The shared-data failure: app shutdown saves rows that a later test counted."""
        await self.sign_up("left@example.com", Role.ADMIN)
        database = self.context.require_accounts().database
        async with database.session() as db:
            await db.execute(insert(metric_minutes), [empty_row(START)])
            await db.execute(insert(metric_flushes), [{"id": "earlier:1", "minute": START}])
        await empty_tables(database)
        async with database.session() as db:
            for table in Base.metadata.sorted_tables:
                count = await db.scalar(select(func.count()).select_from(table))
                self.assertEqual(count, 0, table.name)
            self.assertIsNone(await db.scalar(select(User.id)))

    async def test_the_api_counts_only_this_tests_measurements(self):
        """Saved rows from other runs in the window must not change exact counts."""
        admin = await self.sign_up("admin@example.com", Role.ADMIN)
        store = TelemetryStore()
        with patch.object(telemetry, "STORE", store):
            record("reply_wait", 120)
            response = await self.client.get(
                "/api/admin/metrics?window=24h", headers=admin["headers"]
            )
        body = await response.json()
        reply = next(s for s in body["series"] if s["name"] == "reply_wait")
        self.assertEqual([g["count"] for g in reply["groups"]], [1])


if __name__ == "__main__":
    unittest.main()
