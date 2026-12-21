"""The in-memory measurement store and the measurements taken outside a call."""

import asyncio
import os
import threading
import unittest
from unittest.mock import patch

from prometheus_client import REGISTRY

import llm
import stt
from app.core import telemetry
from app.core.errors import ProviderError
from app.core.resilience import CircuitBreaker
from app.core.telemetry import SERIES, TelemetryStore, record
from app.integrations.chat import ChatClient, Completion
from app.websocket.handler import close_outcome


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.store = TelemetryStore(clock=self.clock, keep_minutes=60)
        patcher = patch.object(telemetry, "STORE", self.store)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_percentiles_are_upper_estimates_within_a_quarter(self):
        for ms in range(1, 1001):
            record("reply_wait", ms)
        stats = self.store.summary("reply_wait", 60)[("", "")]
        self.assertEqual(stats.count, 1000)
        self.assertEqual(stats.peak, 1000)
        self.assertGreaterEqual(stats.p50, 500)
        self.assertLessEqual(stats.p50, 500 * 1.25)
        self.assertGreaterEqual(stats.p95, 950)
        self.assertLessEqual(stats.p95, 1000)  # never above the largest value

    def test_too_few_values_give_no_percentiles(self):
        for _ in range(19):
            record("reply_wait", 100)
        stats = self.store.summary("reply_wait", 60)[("", "")]
        self.assertEqual((stats.count, stats.p50, stats.p95), (19, None, None))

    def test_values_outside_the_declared_lists_become_other(self):
        record("call_events", a="asha@example.com")
        record("llm_latency", 5, "suggest", "HTTP 500 from https://x")
        record("reply_wait", 5, a="a user id")  # no dimensions declared
        self.assertIn(("other", ""), self.store.summary("call_events", 60))
        self.assertIn(("suggest", "other"), self.store.summary("llm_latency", 60))
        self.assertIn(("", ""), self.store.summary("reply_wait", 60))

    def test_every_declared_value_fits_the_planned_columns(self):
        for name, series in SERIES.items():
            self.assertLessEqual(len(name), 32, name)
            for value in (*series.a, *series.b, telemetry.OTHER):
                self.assertLessEqual(len(value), 24, value)

    def test_counters_add_and_gauges_keep_their_last_and_highest_value(self):
        record("ws_closes", a="normal")
        record("ws_closes", 2, a="normal")
        for value in (1, 4, 2):
            record("pages_open", value)
        self.assertEqual(self.store.summary("ws_closes", 60)[("normal", "")].count, 3)
        pages = self.store.summary("pages_open", 60)[("", "")]
        self.assertEqual((pages.last, pages.peak), (2, 4))
        self.assertEqual(self.store.current("pages_open"), 2)

    def test_a_window_covers_whole_minutes_and_old_minutes_are_dropped(self):
        record("reply_wait", 10)
        self.clock.now += 120
        record("reply_wait", 20)
        self.assertEqual(self.store.summary("reply_wait", 60)[("", "")].count, 1)
        self.assertEqual(self.store.summary("reply_wait", 180)[("", "")].count, 2)
        self.clock.now += 61 * 60
        record("reply_wait", 30)
        self.assertEqual(len(self.store._minutes), 1)

    def test_recording_from_many_threads_loses_nothing(self):
        def work():
            for _ in range(2000):
                record("reply_wait", 7)

        threads = [threading.Thread(target=work) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(self.store.summary("reply_wait", 60)[("", "")].count, 16000)

    def test_recording_never_raises(self):
        record("no_such_series", 1)
        record("reply_wait", float("nan"))
        record("reply_wait", -5)  # clock jitter: kept as zero
        with patch.object(self.store, "add", side_effect=RuntimeError("broken")):
            with self.assertLogs("app.core.telemetry", "WARNING") as logs:
                record("ws_closes", a="normal")
                record("ws_closes", a="normal")
        self.assertEqual(len(logs.records), 1)  # once per series
        self.assertEqual(self.store.summary("reply_wait", 60)[("", "")].peak, 0)

    def test_the_prometheus_twin_is_updated_too(self):
        def sample():
            labels = {"type": "set_voice"}
            return REGISTRY.get_sample_value("ws_messages_total", labels) or 0

        before = sample()
        record("ws_messages", a="set_voice")
        self.assertEqual(sample(), before + 1)


class ClassifyTest(unittest.TestCase):
    def test_route_areas(self):
        cases = {
            "/api/auth/login": "api",
            "/ws": "ws",
            "/exotel/ws/{token}": "exotel",
            "/healthz": "health",
            "/metrics": "metrics",
            "/": "static",
            "unmatched": "other",
        }
        for route, area in cases.items():
            self.assertEqual(telemetry.area(route), area, route)

    def test_status_classes(self):
        self.assertEqual(telemetry.status_class(101), "1xx")
        self.assertEqual(telemetry.status_class(404), "4xx")
        self.assertEqual(telemetry.status_class(999), "other")

    def test_close_outcomes(self):
        self.assertEqual(close_outcome(1000, False), "normal")
        self.assertEqual(close_outcome(1001, False), "normal")
        self.assertEqual(close_outcome(1000, True), "server")
        self.assertEqual(close_outcome(1006, False), "abnormal")
        self.assertEqual(close_outcome(None, False), "abnormal")


class Scripted:
    def __init__(self, *answers):
        self.answers = list(answers)

    def complete(self, messages, max_tokens, timeout_s):
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class LanguageModelTest(unittest.TestCase):
    def setUp(self):
        self.store = TelemetryStore()
        patcher = patch.object(telemetry, "STORE", self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = ChatClient(CircuitBreaker("test", threshold=1, cooldown_s=60))

    def outcomes(self):
        return {k: v.count for k, v in self.store.summary("provider_requests", 60).items()}

    def test_success_is_timed_and_tokens_are_counted_by_purpose(self):
        answer = Completion("ok", input_tokens=12, output_tokens=3)
        self.assertEqual(self.client.ask(Scripted(answer), [], 10, 5, purpose="summary"), "ok")
        self.assertEqual(self.store.summary("llm_latency", 60)[("summary", "ok")].count, 1)
        tokens = self.store.summary("llm_tokens", 60)
        self.assertEqual(tokens[("summary", "input")].count, 12)
        self.assertEqual(tokens[("summary", "output")].count, 3)
        self.assertEqual(self.outcomes(), {("llm.summary", "ok"): 1})

    def test_timeouts_failures_and_skips_are_told_apart(self):
        timeout = ProviderError("llm", "ReadTimeout", retryable=False, timeout=True)
        self.assertIsNone(self.client.ask(Scripted(timeout), [], 10, 5, purpose="suggest"))
        self.assertIsNone(self.client.ask(Scripted(), [], 10, 5, purpose="suggest"))  # open
        refused = ProviderError("llm", "HTTP 401", retryable=False)
        other = ChatClient(CircuitBreaker("other"))
        self.assertIsNone(other.ask(Scripted(refused), [], 10, 5, purpose="suggest"))
        self.assertEqual(
            self.outcomes(),
            {
                ("llm.suggest", "timeout"): 1,
                ("llm.suggest", "skipped"): 1,
                ("llm.suggest", "failed"): 1,
            },
        )
        self.assertIn(("suggest", "timeout"), self.store.summary("llm_latency", 60))

    def test_suggestions_and_summaries_say_what_they_are_for(self):
        purposes = []

        def ask(provider, messages, max_tokens, timeout_s, purpose=""):
            purposes.append(purpose)
            return None

        with (
            patch.dict(os.environ, {"LLM_API_KEY": "test-key"}),
            patch.object(llm._CLIENT, "ask", ask),
        ):
            llm.direct_reply("Come at ten", "en-IN")
            llm.summary([{"who": "caller", "text": "Come at ten"}])
            llm._post([{"role": "user", "content": "x"}])
        self.assertEqual(purposes, ["suggest", "summary", ""])


class SpeechSessionTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = TelemetryStore()
        for patcher in (
            patch.object(telemetry, "STORE", self.store),
            patch.object(stt, "backoff", return_value=0),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def run_session(self, failure: Exception) -> None:
        async def refuse(*_args):
            raise failure

        async def on_text(*_args):
            pass

        with patch.object(stt, "_open_prisma", refuse):
            session = stt.BrowserMic(on_text)
            await session.start()
            await asyncio.wait_for(session._task, 5)

    def outcomes(self):
        return {k: v.count for k, v in self.store.summary("provider_requests", 60).items()}

    async def test_reconnections_are_counted_until_it_gives_up(self):
        await self.run_session(OSError("unreachable"))
        self.assertEqual(self.store.summary("stt_reconnects", 60)[("", "")].count, 5)
        self.assertEqual(self.outcomes(), {("stt", "failed"): 6, ("stt", "gave_up"): 1})

    async def test_a_session_that_gives_up_is_no_longer_counted_as_running(self):
        await self.run_session(stt.SpeechUnavailable("HTTP 401"))
        sessions = self.store.summary("stt_sessions", 60)[("", "")]
        self.assertEqual((sessions.peak, sessions.last), (1, 0))
        self.assertEqual(self.outcomes(), {("stt", "gave_up"): 1})


if __name__ == "__main__":
    unittest.main()
