"""The admin metrics API: who may read it, what it accepts and what it returns."""

from unittest.mock import patch

from sqlalchemy.exc import OperationalError

from app.core import telemetry
from app.core.telemetry import SERIES, TelemetryStore
from app.db.models import Role
from tests.platform.base import AppTest

OVERVIEW = "/api/admin/metrics"
SERIES_URL = "/api/admin/metrics/series"
LONG = ",".join(["stt"] * 40)  # over the length limit


class MetricsApiTest(AppTest):
    def setUp(self):
        super().setUp()
        self.store = TelemetryStore()
        patcher = patch.object(telemetry, "STORE", self.store)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def admin(self):
        return await self.sign_up("admin@example.com", Role.ADMIN)

    async def test_only_administrators_may_read_metrics(self):
        anonymous = await self.client.get(OVERVIEW)
        self.assertEqual(anonymous.status, 401)
        for email, role in (("u@example.com", Role.USER), ("o@example.com", Role.OPERATOR)):
            user = await self.sign_up(email, role)
            for path in (OVERVIEW, f"{SERIES_URL}?name=reply_wait"):
                response = await self.client.get(path, headers=user["headers"])
                self.assertEqual(response.status, 403, f"{role} {path}")

    async def test_the_overview_lists_every_series(self):
        admin = await self.admin()
        telemetry.record("reply_wait", 120)
        response = await self.client.get(f"{OVERVIEW}?window=24h", headers=admin["headers"])
        self.assertEqual(response.status, 200)
        body = await response.json()
        self.assertEqual(body["window"], "24h")
        self.assertEqual([s["name"] for s in body["series"]], list(SERIES))
        reply = next(s for s in body["series"] if s["name"] == "reply_wait")
        self.assertEqual(reply["groups"], [
            {"a": "", "b": "", "count": 1, "avg_ms": 120.0, "max_ms": 120.0,
             "p50_ms": None, "p95_ms": None}
        ])  # fmt: skip
        self.assertIn("upper estimate", body["precision"])
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    async def test_a_series_has_bounded_evenly_spaced_points(self):
        admin = await self.admin()
        response = await self.client.get(
            f"{SERIES_URL}?name=llm_latency&window=14d&a=suggest&b=ok", headers=admin["headers"]
        )
        self.assertEqual(response.status, 200)
        body = await response.json()
        self.assertEqual((body["step_minutes"], len(body["points"])), (180, 112))

    async def test_several_values_of_a_dimension_are_added_up(self):
        admin = await self.admin()
        for outcome, times in (("ok", 3), ("cached", 2), ("failed", 1), ("timeout", 4)):
            for _ in range(times):
                telemetry.record("provider_requests", a="tts", b=outcome)

        async def counted(b: str) -> int:
            url = f"{SERIES_URL}?name=provider_requests&a=tts&b={b}"
            response = await self.client.get(url, headers=admin["headers"])
            self.assertEqual(response.status, 200, b)
            body = await response.json()
            self.assertEqual(body["b"], b)  # echoed as given
            return sum(p["count"] for p in body["points"])

        self.assertEqual(await counted("ok,cached"), 5)
        self.assertEqual(await counted("failed,timeout,gave_up"), 5)
        self.assertEqual(await counted("ok"), 3)  # one value works as before
        self.assertEqual(await counted("ok,cached"), await counted("ok") + await counted("cached"))

    async def test_invalid_requests_are_refused_without_details(self):
        admin = await self.admin()
        for query in (
            f"{OVERVIEW}?window=30d",
            f"{OVERVIEW}?window=1h&extra=1",
            f"{SERIES_URL}?name=nope",
            f"{SERIES_URL}",
            f"{SERIES_URL}?name=llm_latency&a=asha@example.com",
            f"{SERIES_URL}?name=reply_wait&a=suggest",  # this series has no dimensions
            f"{SERIES_URL}?name={'x' * 500}",
            f"{SERIES_URL}?name=provider_requests&b=ok,ok",  # repeated
            f"{SERIES_URL}?name=provider_requests&b=ok,",  # empty part
            f"{SERIES_URL}?name=provider_requests&b=ok,asha@example.com",
            f"{SERIES_URL}?name=provider_requests&a={LONG}",
        ):
            response = await self.client.get(query, headers=admin["headers"])
            self.assertEqual(response.status, 422, query)
            body = await response.json()
            self.assertEqual(body["error"]["code"], "validation_failed")
            self.assertNotIn("asha", body["error"]["message"])

    async def test_a_database_failure_is_a_503_without_internals(self):
        admin = await self.admin()

        class Unreachable:
            def session(self):
                raise OperationalError("select", {}, Exception("password=hunter2"))

        # Only the metrics reads fail: signing in still needs the database.
        with (
            patch.object(self.context.metrics, "database", Unreachable()),
            self.assertLogs("app.services.metrics", "WARNING"),
        ):
            response = await self.client.get(OVERVIEW, headers=admin["headers"])
        self.assertEqual(response.status, 503)
        body = await response.json()
        self.assertEqual(body["error"]["code"], "metrics_unavailable")
        self.assertNotIn("hunter2", await response.text())

    async def test_the_worker_runs_with_the_application(self):
        history = self.context.metrics
        self.assertTrue(history.running)
        self.assertTrue(self.store.persistent)
        self.assertGreaterEqual(self.store.current("pages_open"), 0)
        sampled = {m.name for m in self.store.measurements()}
        self.assertTrue({"pages_open", "stt_sessions", "phone_calls_active"} <= sampled)


class ShortRetentionTest(AppTest):
    overrides = {"metrics_retention_days": 7}

    async def test_a_window_longer_than_the_retention_says_so(self):
        admin = await self.sign_up("admin@example.com", Role.ADMIN)

        async def precision(path: str) -> str:
            response = await self.client.get(path, headers=admin["headers"])
            self.assertEqual(response.status, 200)
            return (await response.json())["precision"]

        self.assertNotIn("are kept", await precision(f"{OVERVIEW}?window=7d"))
        self.assertIn("Only the last 7 days are kept", await precision(f"{OVERVIEW}?window=14d"))
        series = f"{SERIES_URL}?name=reply_wait&window=14d"
        self.assertIn("Only the last 7 days are kept", await precision(series))


class MetricsWithoutAccountsTest(AppTest):
    overrides = {"auth_required": False}

    async def test_the_routes_answer_404_like_other_admin_routes(self):
        for path in (OVERVIEW, f"{SERIES_URL}?name=reply_wait", "/api/admin/users"):
            response = await self.client.get(path)
            self.assertEqual(response.status, 404, path)
            self.assertEqual((await response.json())["error"]["code"], "accounts_disabled")

    async def test_gauges_are_still_sampled_but_nothing_is_kept_for_saving(self):
        self.assertFalse(telemetry.STORE.persistent)
        self.assertTrue(self.context.metrics.running)
