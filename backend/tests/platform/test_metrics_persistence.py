"""How saving is going, as the admin metrics API reports it: failed saves by stage,
background task restarts by worker, and the last successful save.

The values come from the existing Prometheus series. They are counts since the
process started, never counts for the requested window, and the answer says so.
"""

import asyncio
import time
from datetime import UTC, datetime
from unittest.mock import patch

from prometheus_client import CollectorRegistry, Counter, Gauge
from sqlalchemy import insert
from sqlalchemy.exc import OperationalError

from app.core import metrics, telemetry
from app.core.telemetry import TelemetryStore, record
from app.db.models import Role, metric_minutes
from app.services import metrics as history_module
from app.services.metrics import MetricsHistory, MetricsUnavailable
from tests.platform.base import AppTest
from tests.platform.test_metrics_history import START, HistoryTest, empty_row

OVERVIEW = "/api/admin/metrics"
SERIES_URL = "/api/admin/metrics/series"
PERSISTENCE_KEYS = {
    "scope",
    "process_started_at",
    "database",
    "unsaved_minutes",
    "save_failures",
    "worker_restarts",
    "last_saved_at",
}
# What the overview returned before this block was added. All must stay.
OVERVIEW_KEYS = {
    "window",
    "from",
    "to",
    "generated_at",
    "unsaved_minutes",
    "dropped_minutes",
    "precision",
    "series",
}
SERIES_KEYS = OVERVIEW_KEYS - {"series"} | {"name", "kind", "a", "b", "step_minutes", "points"}


def parse(stamp: str) -> datetime:
    """A UTC timestamp as the API writes it: seconds, ending in Z."""
    assert stamp.endswith("Z") and "." not in stamp, stamp  # noqa: S101 - test helper
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def fresh_instruments(test) -> None:
    """The three series, new and at zero, in a registry of their own."""
    registry = CollectorRegistry()
    replacements = {
        "metrics_save_failures": Counter(
            "metrics_save_failures_total", "test", ["stage"], registry=registry
        ),
        "metrics_worker_restarts": Counter(
            "metrics_worker_restarts_total", "test", ["worker"], registry=registry
        ),
        "metrics_last_save": Gauge(
            "metrics_last_save_timestamp_seconds", "test", registry=registry
        ),
    }
    for name, value in replacements.items():
        patcher = patch.object(metrics, name, value)
        patcher.start()
        test.addCleanup(patcher.stop)


class Broken(Exception):
    pass


class PersistenceTest(HistoryTest):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        fresh_instruments(self)

    async def fail_writes(self):
        raise OperationalError("insert", {}, Exception("database is down"))

    # --- empty and unavailable --------------------------------------------------

    async def test_a_process_that_has_not_saved_reports_zeros_and_no_time(self):
        before = time.time()
        report = self.history.persistence()
        self.assertEqual(set(report), PERSISTENCE_KEYS)
        self.assertEqual(report["scope"], "process")
        self.assertTrue(report["database"])
        # Every declared stage and worker is listed, at 0 until it first counts.
        self.assertEqual(report["save_failures"], {"save": 0, "retention": 0, "shutdown": 0})
        self.assertEqual(report["worker_restarts"], {"sampler": 0, "saver": 0})
        self.assertIsNone(report["last_saved_at"])
        started = parse(report["process_started_at"])
        self.assertEqual(started.tzinfo, UTC)
        self.assertLessEqual(started.timestamp(), before)

    async def test_without_a_database_nothing_is_saved_and_it_says_so(self):
        history = MetricsHistory(None, 14, store=lambda: self.store)
        report = history.persistence()
        self.assertFalse(report["database"])
        self.assertIsNone(report["last_saved_at"])
        with self.assertRaises(MetricsUnavailable):
            await history.overview("1h")

    async def test_it_needs_no_database_and_does_not_wait_for_the_lock(self):
        class Unreachable:
            def __getattr__(self, name):
                raise AssertionError(f"the database was used: {name}")

        await self.lock_held_elsewhere()
        with patch.object(self.history, "database", Unreachable()):
            report = self.history.persistence()  # synchronous: no I/O, no lock
        self.assertTrue(report["database"])

    async def lock_held_elsewhere(self) -> None:
        await self.history.lock.acquire()
        self.addCleanup(self.history.lock.release)

    # --- save failures, by stage ------------------------------------------------

    async def test_save_failures_are_counted_by_stage(self):
        record("reply_wait", 10)
        self.clock.advance(3)
        with (
            patch.object(self.history, "_write", side_effect=Broken),
            self.assertLogs("app.services.metrics", "WARNING"),
        ):
            await self.history._guarded(lambda: self.history.save(START + 2), "save")
            await self.history._guarded(lambda: self.history.save(START + 2), "save")
        with (
            patch.object(self.history, "delete_expired", side_effect=Broken),
            self.assertLogs("app.services.metrics", "WARNING"),
        ):
            await self.history._guarded(self.history.delete_expired, "retention")
        self.assertEqual(
            self.history.persistence()["save_failures"], {"save": 2, "retention": 1, "shutdown": 0}
        )

    async def test_a_failed_shutdown_save_is_counted(self):
        record("reply_wait", 10)
        with (
            patch.object(self.history, "_write", side_effect=Broken),
            self.assertLogs("app.services.metrics", "ERROR"),
        ):
            await self.history.stop()
        self.assertEqual(self.history.persistence()["save_failures"]["shutdown"], 1)

    # --- worker restarts, by worker ---------------------------------------------

    async def test_restarts_are_counted_by_worker(self):
        real_sample, real_guarded = self.history.sample_gauges, self.history._guarded
        sampled, guarded = [], []

        def flaky_sample():
            sampled.append(1)
            if len(sampled) == 1:
                raise Broken
            real_sample()

        async def flaky_guarded(work, stage):
            guarded.append(stage)
            if len(guarded) <= 2:  # the saver itself breaks twice
                raise Broken
            await real_guarded(work, stage)

        with (
            patch.object(history_module, "RESTART_FIRST_DELAY_S", 0.01),
            patch.object(self.history, "sample_gauges", flaky_sample),
            patch.object(self.history, "_guarded", flaky_guarded),
            patch.object(self.history, "_until_next_tick", lambda: 0.01),
            self.assertLogs("app.services.metrics", "ERROR"),
        ):
            await self.history.start()
            async with asyncio.timeout(5):
                while len(sampled) < 2 or len(guarded) < 3:
                    await asyncio.sleep(0.01)
            await self.history.stop()
        self.assertEqual(self.history.persistence()["worker_restarts"], {"sampler": 1, "saver": 2})

    # --- last successful save ---------------------------------------------------

    async def test_the_last_save_is_a_utc_time_and_a_failure_leaves_it_alone(self):
        record("reply_wait", 10)
        self.clock.advance(3)
        before = int(time.time())
        await self.history.save(START + 2)
        saved = self.history.persistence()["last_saved_at"]
        self.assertGreaterEqual(parse(saved).timestamp(), before)
        self.assertLessEqual(parse(saved).timestamp(), time.time())

        # The database goes away: the time stays where it was, so a reader can see
        # it getting older, and the failures and the backlog grow.
        self.clock.advance(3)
        record("reply_wait", 10)
        self.clock.advance(3)
        with (
            patch.object(self.history, "_write", side_effect=self.fail_writes),
            self.assertLogs("app.services.metrics", "WARNING"),
        ):
            await self.history._guarded(lambda: self.history.save(START + 8), "save")
        report = self.history.persistence()
        self.assertEqual(report["last_saved_at"], saved)
        self.assertEqual(report["save_failures"]["save"], 1)
        self.assertGreater(self.store.unsaved_count(), 0)

    async def test_saving_nothing_is_not_a_save(self):
        self.assertEqual(await self.history.save(START), 0)
        self.assertIsNone(self.history.persistence()["last_saved_at"])

    # --- windows ----------------------------------------------------------------

    async def test_counts_are_for_the_process_whatever_the_window(self):
        # One measurement two hours ago, in the database: in the 24-hour window only.
        async with self.database.session() as db:
            await db.execute(insert(metric_minutes), [empty_row(START - 120)])
            await db.commit()
        with (
            patch.object(self.history, "_write", side_effect=Broken),
            self.assertLogs("app.services.metrics", "WARNING"),
        ):
            record("reply_wait", 10)
            self.clock.advance(3)
            await self.history._guarded(lambda: self.history.save(START + 2), "save")
        hour = await self.history.overview("1h")
        day = await self.history.overview("24h")
        reply = lambda body: next(s for s in body["series"] if s["name"] == "reply_wait")  # noqa: E731
        self.assertEqual(reply(hour)["groups"][0]["count"], 1)  # windowed
        self.assertEqual(reply(day)["groups"][0]["count"], 2)
        self.assertEqual(hour["persistence"], day["persistence"])  # not windowed
        self.assertEqual(hour["persistence"]["scope"], "process")
        self.assertEqual(hour["persistence"]["save_failures"]["save"], 1)

    async def test_a_database_that_cannot_be_read_still_gives_503(self):
        class Unreachable:
            def session(self):
                raise OperationalError("select", {}, Exception("down"))

        with (
            patch.object(self.history, "database", Unreachable()),
            self.assertLogs("app.services.metrics", "WARNING"),
            self.assertRaises(MetricsUnavailable),
        ):
            await self.history.overview("1h")
        # The figures are still there for Prometheus, which needs no database.
        self.assertEqual(set(self.history.persistence()), PERSISTENCE_KEYS)


class BacklogTest(PersistenceTest):
    """The backlog is the whole process's, never the window's (audit finding M1)."""

    async def outage(self, minutes: int) -> None:
        """`minutes` of measurements while every save fails."""
        with (
            patch.object(self.history, "_write", side_effect=self.fail_writes),
            self.assertLogs("app.services.metrics", "WARNING"),
        ):
            for _ in range(minutes):
                record("reply_wait", 10)
                self.history.sample_tick()
                self.clock.advance(1)
            await self.history._guarded(
                lambda: self.history.save(self.store.minute_now() - 2), "save"
            )

    async def test_the_backlog_is_the_same_for_every_window(self):
        await self.outage(90)
        answers = [await self.history.overview(w) for w in ("1h", "6h", "24h", "7d", "14d")]
        backlogs = {a["persistence"]["unsaved_minutes"] for a in answers}
        self.assertEqual(backlogs, {self.store.unsaved_count()})
        # The window's own count stays as it was, and differs.
        self.assertLessEqual(answers[0]["unsaved_minutes"], 60)
        self.assertGreaterEqual(answers[2]["unsaved_minutes"], 90)

    async def test_a_ten_hour_outage_shows_about_600_minutes_not_60(self):
        await self.outage(600)
        hour = await self.history.overview("1h")
        backlog = hour["persistence"]["unsaved_minutes"]
        self.assertGreaterEqual(backlog, 600)
        self.assertLessEqual(backlog, 602)  # plus the open minute or two
        self.assertLessEqual(hour["unsaved_minutes"], 60)  # what the page used to show
        self.assertEqual(hour["dropped_minutes"], 0)  # under the 12-hour limit

    async def test_nothing_waits_when_everything_is_saved(self):
        record("reply_wait", 10)
        self.clock.advance(3)
        await self.history.save_all()
        self.assertEqual(self.history.persistence()["unsaved_minutes"], 0)

    async def test_without_a_database_nothing_is_held_for_saving(self):
        self.store.set_persistent(False)
        record("reply_wait", 10)
        history = MetricsHistory(None, 14, store=lambda: self.store)
        self.assertEqual(history.persistence()["unsaved_minutes"], 0)


class PersistenceApiTest(AppTest):
    def setUp(self):
        super().setUp()
        patcher = patch.object(telemetry, "STORE", TelemetryStore())
        patcher.start()
        self.addCleanup(patcher.stop)
        fresh_instruments(self)

    async def test_administrators_get_the_block_and_old_fields_are_unchanged(self):
        admin = await self.sign_up("admin@example.com", Role.ADMIN)
        await self.context.metrics.stop()  # its own saves would move the time below
        metrics.metrics_save_failures.labels("save").inc(3)
        metrics.metrics_worker_restarts.labels("saver").inc()
        metrics.metrics_last_save.set(1_798_000_000.75)
        response = await self.client.get(f"{OVERVIEW}?window=6h", headers=admin["headers"])
        self.assertEqual(response.status, 200)
        body = await response.json()
        self.assertEqual(set(body), OVERVIEW_KEYS | {"persistence"})
        self.assertIsInstance(body["unsaved_minutes"], int)
        self.assertIsInstance(body["dropped_minutes"], int)
        persistence = body["persistence"]
        self.assertEqual(set(persistence), PERSISTENCE_KEYS)
        self.assertEqual(persistence["save_failures"], {"save": 3, "retention": 0, "shutdown": 0})
        self.assertEqual(persistence["worker_restarts"], {"sampler": 0, "saver": 1})
        self.assertEqual(persistence["last_saved_at"], "2026-12-23T04:26:40Z")
        self.assertTrue(persistence["database"])

    async def test_the_series_answer_is_unchanged(self):
        admin = await self.sign_up("admin@example.com", Role.ADMIN)
        response = await self.client.get(f"{SERIES_URL}?name=reply_wait", headers=admin["headers"])
        self.assertEqual(set(await response.json()), SERIES_KEYS)

    async def test_others_get_nothing(self):
        anonymous = await self.client.get(OVERVIEW)
        self.assertEqual(anonymous.status, 401)
        self.assertNotIn("save_failures", await anonymous.text())
        for email, role in (("u@example.com", Role.USER), ("o@example.com", Role.OPERATOR)):
            user = await self.sign_up(email, role)
            response = await self.client.get(OVERVIEW, headers=user["headers"])
            self.assertEqual(response.status, 403, role)
            self.assertNotIn("save_failures", await response.text())

    async def test_only_counts_times_and_fixed_names(self):
        admin = await self.sign_up("admin@example.com", Role.ADMIN)
        persistence = (await (await self.client.get(OVERVIEW, headers=admin["headers"])).json())[
            "persistence"
        ]
        self.assertEqual(set(persistence["save_failures"]), set(metrics.SAVE_STAGES))
        self.assertEqual(set(persistence["worker_restarts"]), set(metrics.METRICS_WORKERS))
        for value in (
            *persistence["save_failures"].values(),
            *persistence["worker_restarts"].values(),
        ):
            self.assertIsInstance(value, int)
        self.assertNotIn("admin@example.com", str(persistence))
