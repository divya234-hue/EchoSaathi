"""Telemetry minutes saved to the database: merging, retries, retention and reads."""

import asyncio
import tempfile
import unittest
from typing import Any
from unittest.mock import patch

from sqlalchemy import func, insert, select
from sqlalchemy.exc import IntegrityError, OperationalError

from app.core import telemetry
from app.core.config import ConfigError, Settings
from app.core.telemetry import BOUNDS_MS, TelemetryStore, record
from app.db.engine import Database
from app.db.models import BUCKET_COLUMNS, BUCKET_COUNT, metric_flushes, metric_minutes
from app.services import metrics as history_module
from app.services.metrics import WINDOWS, MetricsHistory, MetricsUnavailable
from tests.platform.base import database_url, empty_tables

START = 29_000_000  # a minute, in minutes since 1970


class Clock:
    def __init__(self, minute: int = START) -> None:
        self.now = minute * 60.0 + 5

    def __call__(self) -> float:
        return self.now

    def advance(self, minutes: float) -> None:
        self.now += minutes * 60


def empty_row(minute: int, series: str = "reply_wait", count: int = 1) -> dict[str, Any]:
    return {
        "minute": minute,
        "series": series,
        "dim_a": "",
        "dim_b": "",
        "count": count,
        "sum_value": 10.0 * count,
        "max_value": 10.0,
        "last_value": 0.0,
        "bucket_version": 1,
        **dict.fromkeys(BUCKET_COLUMNS, 0),
    }


class HistoryTest(unittest.IsolatedAsyncioTestCase):
    retention_days = 14

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.url = database_url(folder.name)  # migrates, so before the event loop runs

    async def asyncSetUp(self) -> None:
        self.database = Database(self.url)
        await empty_tables(self.database)  # PostgreSQL: one database per run
        self.clock = Clock()
        self.store = TelemetryStore(clock=self.clock, persistent=True)
        patcher = patch.object(telemetry, "STORE", self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.history = self.new_history()

    async def asyncTearDown(self) -> None:
        await self.database.close()

    def new_history(self) -> MetricsHistory:
        return MetricsHistory(self.database, self.retention_days, store=lambda: self.store)

    async def rows(self, series: str | None = None) -> list[Any]:
        query = select(metric_minutes).order_by(metric_minutes.c.minute)
        if series:
            query = query.where(metric_minutes.c.series == series)
        async with self.database.session() as db:
            return list((await db.execute(query)).mappings())

    async def total(self, series: str) -> int:
        return sum(row["count"] for row in await self.rows(series))

    async def save_all(self) -> int:
        return await self.history.save_all()


class StorageTest(HistoryTest):
    async def test_one_row_per_minute_series_and_dimensions(self):
        async with self.database.session() as db:
            await db.execute(insert(metric_minutes), [empty_row(START)])
        with self.assertRaises(IntegrityError):
            async with self.database.session() as db:
                await db.execute(insert(metric_minutes), [empty_row(START)])
        other = {**empty_row(START), "dim_a": "x"}
        async with self.database.session() as db:
            await db.execute(insert(metric_minutes), [empty_row(START + 1), other])
        self.assertEqual(len(await self.rows()), 3)

    def test_the_bucket_columns_match_the_bounds(self):
        self.assertEqual(len(BOUNDS_MS) + 1, BUCKET_COUNT)
        self.assertEqual(len(BUCKET_COLUMNS), BUCKET_COUNT)

    async def test_a_saved_minute_holds_counts_sums_peaks_and_buckets(self):
        for ms in (5, 12, 300):
            record("reply_wait", ms)
        record("call_events", 3, a="reply")
        self.clock.advance(3)
        self.assertEqual(await self.history.save(self.store.minute_now() - 2), 1)

        [timing] = await self.rows("reply_wait")
        self.assertEqual((timing["minute"], timing["count"]), (START, 3))
        self.assertEqual((timing["sum_value"], timing["max_value"]), (317, 300))
        self.assertEqual(sum(timing[c] for c in BUCKET_COLUMNS), 3)
        self.assertEqual(timing["b00"], 1)  # 5 ms is in the first bucket
        [counter] = await self.rows("call_events")
        self.assertEqual((counter["dim_a"], counter["count"]), ("reply", 3))


class SavingTest(HistoryTest):
    async def test_minutes_wait_for_the_grace_period(self):
        record("reply_wait", 10)
        self.clock.advance(2)  # minute START ended a minute ago
        self.assertEqual(await self.history.save(self.store.minute_now() - 2), 0)
        self.clock.advance(1)
        self.assertEqual(await self.history.save(self.store.minute_now() - 2), 1)

    async def test_saving_again_never_counts_twice(self):
        record("reply_wait", 10)
        self.clock.advance(3)
        await self.history.save(self.store.minute_now() - 2)
        await self.history.save(self.store.minute_now() - 2)
        await self.save_all()
        self.assertEqual(await self.total("reply_wait"), 1)

    async def test_a_minute_saved_by_an_earlier_run_is_added_to(self):
        record("reply_wait", 10)
        record("pages_open", 2)
        await self.save_all()  # the earlier run shuts down mid-minute

        self.store = TelemetryStore(clock=self.clock, persistent=True)  # a new process
        later = self.new_history()
        with patch.object(telemetry, "STORE", self.store):
            record("reply_wait", 30)
            record("pages_open", 5)
            await later.save_all()

        [row] = await self.rows("reply_wait")
        self.assertEqual((row["count"], row["sum_value"], row["max_value"]), (2, 40, 30))
        self.assertEqual(sum(row[c] for c in BUCKET_COLUMNS), 2)
        [gauge] = await self.rows("pages_open")
        self.assertEqual((gauge["max_value"], gauge["last_value"]), (5, 5))

    async def test_a_failed_save_keeps_the_minutes_and_is_retried(self):
        record("reply_wait", 10)
        self.clock.advance(3)

        def broken():
            raise OperationalError("insert", {}, Exception("database is down"))

        with patch.object(self.database, "session", broken), self.assertRaises(OperationalError):
            await self.history.save(self.store.minute_now() - 2)
        self.assertEqual(await self.rows(), [])
        self.assertEqual(len(self.store.unsaved(["reply_wait"], 0)), 1)

        self.assertEqual(await self.history.save(self.store.minute_now() - 2), 1)
        self.assertEqual(await self.total("reply_wait"), 1)
        self.assertEqual(self.store.unsaved(["reply_wait"], 0), [])

    async def test_a_retry_after_an_unclear_commit_is_skipped(self):
        record("reply_wait", 10)
        self.clock.advance(3)
        original = self.store.mark_saved
        with patch.object(self.store, "mark_saved", lambda _m: None):  # "the commit failed"
            await self.history.save(self.store.minute_now() - 2)
        self.store.mark_saved = original  # type: ignore[method-assign]
        await self.history.save(self.store.minute_now() - 2)  # the retry
        self.assertEqual(await self.total("reply_wait"), 1)
        self.assertEqual(self.store.unsaved(["reply_wait"], 0), [])

    async def test_measurements_arriving_during_a_save_are_kept_for_the_next(self):
        record("reply_wait", 10)
        self.clock.advance(3)
        write = self.history._write

        async def slow_write(database, chunk):
            record("reply_wait", 20)  # the current minute is still open
            await asyncio.sleep(0)
            await write(database, chunk)

        with patch.object(self.history, "_write", slow_write):
            await self.history.save(self.store.minute_now() - 2)
        self.assertEqual(await self.total("reply_wait"), 1)
        await self.save_all()
        self.assertEqual(await self.total("reply_wait"), 2)

    async def test_a_late_measurement_goes_to_the_next_open_minute(self):
        record("reply_wait", 10)
        await self.save_all()  # closes the current minute, as at shutdown
        record("reply_wait", 20)  # same clock minute, already saved
        [late] = self.store.unsaved(["reply_wait"], 0)
        self.assertEqual(late.minute, START + 1)
        await self.save_all()
        self.assertEqual([r["minute"] for r in await self.rows("reply_wait")], [START, START + 1])
        self.assertEqual(await self.total("reply_wait"), 2)

    async def test_shutdown_saves_the_current_minute(self):
        await self.history.start()
        record("reply_wait", 10)
        await self.history.stop()
        self.assertEqual(await self.total("reply_wait"), 1)
        self.assertFalse(self.store.persistent)

    async def test_the_task_saves_on_its_own_each_minute(self):
        record("reply_wait", 10)
        self.clock.now = (START + 3) * 60 + 59.95  # the next tick is 50 ms away
        with patch.object(history_module, "TICK_OFFSET_S", 0):
            await self.history.start()
            async with asyncio.timeout(5):
                while not await self.rows("reply_wait"):
                    await asyncio.sleep(0.02)
            await self.history.stop()
        self.assertEqual(await self.total("reply_wait"), 1)

    async def test_a_catch_up_after_an_outage_is_saved_in_chunks(self):
        for _ in range(75):
            record("reply_wait", 10)
            self.clock.advance(1)
        self.assertEqual(await self.history.save(self.store.minute_now() - 2), 73)
        self.assertEqual(len(await self.rows("reply_wait")), 73)


class GaugeTest(HistoryTest):
    async def test_an_unchanged_gauge_has_a_level_every_minute(self):
        record("phone_calls_active", 1)
        for _ in range(5):
            self.clock.advance(1)
            self.history.sample_gauges()
        await self.save_all()
        rows = await self.rows("phone_calls_active")
        self.assertEqual([r["minute"] for r in rows], list(range(START, START + 6)))
        self.assertTrue(all(r["last_value"] == 1 for r in rows))
        never_set = await self.rows("stt_sessions")
        self.assertEqual(len(never_set), 5)  # sampled at 0
        self.assertTrue(all(r["last_value"] == 0 for r in never_set))


class MemoryTest(unittest.TestCase):
    def test_without_a_database_old_minutes_are_dropped(self):
        clock = Clock()
        store = TelemetryStore(clock=clock, keep_minutes=120)
        for _ in range(300):
            store.add("reply_wait", "timing", "", "", 10)
            clock.advance(1)
        self.assertLessEqual(len(store._minutes), 121)

    def test_unsaved_minutes_are_kept_through_an_outage_up_to_a_limit(self):
        clock = Clock()
        store = TelemetryStore(
            clock=clock, keep_minutes=120, max_pending_minutes=600, persistent=True
        )
        with self.assertLogs("app.core.telemetry", "WARNING"):
            for _ in range(24 * 60):
                store.add("reply_wait", "timing", "", "", 10)
                clock.advance(1)
        self.assertLessEqual(len(store._minutes), 601)
        self.assertEqual(store.dropped_minutes, 24 * 60 - 600)
        self.assertGreater(len(store._minutes), 300)  # kept far past the two hours

    def test_saved_minutes_are_dropped_after_two_hours(self):
        clock = Clock()
        store = TelemetryStore(clock=clock, keep_minutes=120, persistent=True)
        for _ in range(200):
            store.add("reply_wait", "timing", "", "", 10)
            clock.advance(1)
        store.mark_saved(store.close_before(store.minute_now(), 1000))
        self.assertLessEqual(len(store._minutes), 121)

    def test_reading_copies_open_minutes_only(self):
        clock = Clock()
        store = TelemetryStore(clock=clock, persistent=True)
        store.add("reply_wait", "timing", "", "", 10)
        [held] = store.unsaved(["reply_wait"], 0)
        store.add("reply_wait", "timing", "", "", 10)
        self.assertEqual(held.cell.count, 1)  # a copy: the open minute moved on


class RetentionTest(HistoryTest):
    retention_days = 1

    async def test_only_rows_past_the_retention_are_deleted_in_batches(self):
        now = self.store.minute_now()
        ages = [3 * 24 * 60, 2 * 24 * 60, 24 * 60 + 1, 24 * 60, 60, 0]
        async with self.database.session() as db:
            await db.execute(insert(metric_minutes), [empty_row(now - age) for age in ages])
            await db.execute(insert(metric_flushes), [{"id": "old:1", "minute": now - 3000}])
        with patch.object(history_module, "DELETE_SLICE_MINUTES", 30):
            self.assertEqual(await self.history.delete_expired(), 3)
        kept = [now - row["minute"] for row in await self.rows()]
        self.assertEqual(kept, [24 * 60, 60, 0])
        async with self.database.session() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(metric_flushes)), 0)

    async def test_unsaved_minutes_are_never_deleted(self):
        record("reply_wait", 10)
        self.clock.advance(3 * 24 * 60)
        await self.history.delete_expired()
        self.assertEqual(len(self.store.unsaved(["reply_wait"], 0)), 1)

    def test_the_retention_setting_is_bounded(self):
        self.assertEqual(Settings.from_env({"AUTH_REQUIRED": "0"}).metrics_retention_days, 14)
        for good in ("1", "90"):
            env = {"AUTH_REQUIRED": "0", "METRICS_RETENTION_DAYS": good}
            self.assertEqual(Settings.from_env(env).metrics_retention_days, int(good))
        for bad in ("0", "91", "-3", "fourteen"):
            with self.assertRaises(ConfigError) as caught:
                Settings.from_env({"AUTH_REQUIRED": "0", "METRICS_RETENTION_DAYS": bad})
            self.assertIn("metrics_retention_days", str(caught.exception))
            self.assertNotIn(bad, str(caught.exception).replace("metrics_retention_days", ""))


class ReadingTest(HistoryTest):
    async def test_the_overview_adds_the_database_and_memory_together(self):
        for ms in range(1, 501):
            record("reply_wait", ms)
        self.clock.advance(3)
        await self.history.save(self.store.minute_now() - 2)
        for ms in range(501, 1001):
            record("reply_wait", ms)  # the current minute, only in memory
        record("phone_calls_active", 2)

        body = await self.history.overview("1h")
        by_name = {s["name"]: s for s in body["series"]}
        [group] = by_name["reply_wait"]["groups"]
        self.assertEqual((group["count"], group["max_ms"]), (1000, 1000))
        self.assertEqual(group["avg_ms"], 500.5)
        self.assertGreaterEqual(group["p50_ms"], 500)
        self.assertLessEqual(group["p50_ms"], 500 * 1.25)
        self.assertGreaterEqual(group["p95_ms"], 950)
        self.assertLessEqual(group["p95_ms"], 1000)
        self.assertEqual(by_name["phone_calls_active"]["current"], 2)
        self.assertEqual(body["unsaved_minutes"], 1)

    async def test_a_minute_is_never_counted_from_both_places(self):
        record("reply_wait", 10)
        self.clock.advance(3)
        await self.history.save(self.store.minute_now() - 2)
        body = await self.history.overview("1h")
        [group] = next(s for s in body["series"] if s["name"] == "reply_wait")["groups"]
        self.assertEqual(group["count"], 1)

    async def test_few_values_give_no_percentiles(self):
        record("reply_wait", 10)
        body = await self.history.overview("1h")
        [group] = next(s for s in body["series"] if s["name"] == "reply_wait")["groups"]
        self.assertEqual((group["p50_ms"], group["p95_ms"]), (None, None))

    async def test_a_series_is_evenly_spaced_and_bounded(self):
        for window, (minutes, step) in WINDOWS.items():
            body = await self.history.series("reply_wait", window)
            self.assertEqual(len(body["points"]), -(-minutes // step))
            self.assertLessEqual(len(body["points"]), 170)
            self.assertEqual(body["step_minutes"], step)

    async def test_a_series_combines_minutes_into_steps_and_filters_dimensions(self):
        async with self.database.session() as db:
            rows = [
                {**empty_row(START - m, "call_events", 2), "dim_a": "reply", "sum_value": 0}
                for m in range(1, 11)
            ]
            rows.append({**empty_row(START - 1, "call_events", 7), "dim_a": "transcript"})
            await db.execute(insert(metric_minutes), rows)
        record("call_events", 1, a="reply")
        body = await self.history.series("call_events", "6h", a="reply")
        counts = [p["count"] for p in body["points"]]
        self.assertEqual(sum(counts), 21)
        self.assertEqual(counts[-1], 9)  # the last five minutes: 4 saved × 2, 1 in memory
        everything = await self.history.series("call_events", "6h")
        self.assertEqual(sum(p["count"] for p in everything["points"]), 28)

    async def test_gauge_averages_use_the_level_of_each_minute(self):
        record("pages_open", 4)
        self.clock.advance(1)
        record("pages_open", 2)
        body = await self.history.series("pages_open", "1h")
        last_two = body["points"][-2:]
        self.assertEqual([p["average"] for p in last_two], [4, 2])
        overview = await self.history.overview("1h")
        [group] = next(s for s in overview["series"] if s["name"] == "pages_open")["groups"]
        self.assertEqual((group["peak"], group["average"]), (4, 3))

    async def test_a_database_failure_is_a_safe_error(self):
        def broken():
            raise OperationalError("select", {}, Exception("password=hunter2 host=db"))

        with (
            patch.object(self.database, "session", broken),
            self.assertLogs("app.services.metrics", "WARNING") as logs,
            self.assertRaises(MetricsUnavailable) as caught,
        ):
            await self.history.overview("1h")
        self.assertNotIn("hunter2", caught.exception.message)
        self.assertNotIn("hunter2", "\n".join(logs.output))

    async def test_reading_a_long_window_does_not_block_the_event_loop(self):
        rows = [{**empty_row(START - m), "b05": 1} for m in range(14 * 24 * 60)]
        async with self.database.session() as db:
            for i in range(0, len(rows), 2000):
                await db.execute(insert(metric_minutes), rows[i : i + 2000])
        ticks = 0

        async def heartbeat():
            nonlocal ticks
            while True:
                ticks += 1
                await asyncio.sleep(0)

        beat = asyncio.create_task(heartbeat())
        body = await self.history.overview("14d")
        beat.cancel()
        [group] = next(s for s in body["series"] if s["name"] == "reply_wait")["groups"]
        self.assertEqual(group["count"], 14 * 24 * 60)
        self.assertGreater(ticks, 10)  # the loop kept running while the database worked


class PrivacyTest(HistoryTest):
    async def test_only_declared_names_and_values_reach_the_database(self):
        record("call_events", a="asha@example.com")
        record("llm_latency", 50, "suggest", "HTTP 500 from https://x/?key=secret")
        record("reply_wait", 5, a="9876543210")
        record("provider_requests", a="user-1234", b="Come at ten tomorrow")
        await self.save_all()
        rows = await self.rows()
        self.assertTrue(rows)
        for row in rows:
            spec = telemetry.SERIES[row["series"]]
            self.assertIn(row["dim_a"], (*spec.a, telemetry.OTHER) if spec.a else ("",))
            self.assertIn(row["dim_b"], (*spec.b, telemetry.OTHER) if spec.b else ("",))
        text = repr(rows)
        for secret in ("asha", "secret", "9876543210", "user-1234", "Come at ten"):
            self.assertNotIn(secret, text)

    def test_the_tables_have_no_personal_columns(self):
        for table in (metric_minutes, metric_flushes):
            self.assertEqual(table.foreign_keys, set())
            for column in table.columns:
                for word in ("user", "email", "phone", "conversation", "text", "lang", "call"):
                    self.assertNotIn(word, column.name)


if __name__ == "__main__":
    unittest.main()


class SeveralValuesTest(HistoryTest):
    async def test_saved_and_unsaved_counts_are_added_up_across_values(self):
        for outcome in ("ok", "cached", "failed"):
            telemetry.record("provider_requests", a="tts", b=outcome)
        self.clock.advance(3)
        await self.save_all()  # these three are now in the database
        for outcome in ("ok", "cached", "failed"):
            telemetry.record("provider_requests", a="tts", b=outcome)  # these in memory
        self.clock.advance(2)  # save_all closed this minute: they went to the next one
        served = await self.history.series("provider_requests", "1h", "tts", "ok,cached")
        self.assertEqual(sum(p["count"] for p in served["points"]), 4)
        everything = await self.history.series("provider_requests", "1h", "tts")
        self.assertEqual(sum(p["count"] for p in everything["points"]), 6)
