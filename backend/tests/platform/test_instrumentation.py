"""Measurements taken during real calls, with fake providers."""

import asyncio
from unittest.mock import patch

import exotel
import llm
from app.core import telemetry
from app.core.telemetry import SERIES, TelemetryStore
from app.websocket import call as calls
from tests.platform.base import AppTest, FakeMic
from tests.platform.test_carrier import ASHA_LINE, PhoneTest


class InstrumentationTest(AppTest):
    def setUp(self):
        super().setUp()
        self.store = TelemetryStore()
        patcher = patch.object(telemetry, "STORE", self.store)
        patcher.start()
        self.addCleanup(patcher.stop)

    def counts(self, name):
        return {dims: stats.count for dims, stats in self.store.summary(name, 60).items()}

    async def listening_page(self, user=None):
        ws = await self.open_page(user or await self.sign_up())
        await ws.send_json({"type": "start_capture"})
        await self.until(ws, "capture")
        return ws, FakeMic.instances[-1]

    async def test_replies_are_timed_from_arrival_to_first_audio(self):
        ws, _ = await self.listening_page()
        await ws.send_json({"type": "reply", "text": "Yes", "id": "r1"})
        await ws.send_json({"type": "reply", "text": "Yes", "id": "r1"})  # resent
        await ws.send_json({"type": "reply", "text": "Later", "id": "r2"})
        await self.until(ws, "speak")
        await self.until(ws, "speak")
        await self.eventually(lambda: "reply_first_audio" in self.names())

        self.assertEqual(self.counts("call_events"), {("reply", ""): 2, ("reply_duplicate", ""): 1})
        self.assertEqual(self.counts("reply_wait"), {("", ""): 2})
        first_audio = self.store.summary("reply_first_audio", 60)[("page", "uncached")]
        self.assertEqual(first_audio.count, 2)
        self.assertGreaterEqual(first_audio.peak, 40)  # the fake provider's 40 ms
        self.assertEqual(self.counts("tts_first_audio"), {("", ""): 2})
        self.assertEqual(self.counts("provider_requests"), {("tts", "ok"): 2})

    async def test_a_failed_reply_is_counted_and_not_timed(self):
        async def broken(*_args, **_kwargs):
            raise RuntimeError("provider detail")

        ws, _ = await self.listening_page()
        with patch.object(calls.tts, "stream_pcm", broken):
            await ws.send_json({"type": "reply", "text": "Yes"})
            await self.until(ws, "error")
        self.assertEqual(self.counts("provider_requests"), {("tts", "failed"): 1})
        self.assertNotIn("reply_first_audio", self.names())

    async def test_transcripts_and_their_reported_latency(self):
        ws, mic = await self.listening_page()
        await mic.on_text("Come at ten tomorrow", "hi-IN", 180, 1500)
        await mic.on_text("…", "hi-IN", 90, 300)
        self.assertEqual(self.counts("call_events"), {("transcript", ""): 1, ("unusable", ""): 1})
        latency = self.store.summary("stt_reported_latency", 60)[("", "")]
        self.assertEqual((latency.count, latency.peak), (2, 180))
        self.assertEqual(self.store.summary("stt_segment", 60)[("", "")].peak, 1500)

    async def test_suggestions_by_outcome(self):
        answers = iter(["Yes, at ten", None])

        def reply(*_args):
            return next(answers)

        ws, mic = await self.listening_page()
        with (
            patch.object(llm, "available", return_value=True),
            patch.object(llm, "direct_reply", reply),
        ):
            await mic.on_text("Will you come at ten?", "en-IN", 100, 1500)
            await self.until(ws, "suggest")
            await mic.on_text("Hello there friend", "en-IN", 100, 1500)
            await self.eventually(lambda: ("empty", "") in self.counts("suggestions"))
        self.assertEqual(self.counts("suggestions"), {("ok", ""): 1, ("empty", ""): 1})
        self.assertEqual(self.counts("suggestion_latency"), {("", ""): 1})

    async def test_a_slow_suggestion_counts_as_a_timeout(self):
        def slow(*_args):
            import time

            time.sleep(0.3)
            return "late"

        ws, mic = await self.listening_page()
        with (
            patch.object(llm, "available", return_value=True),
            patch.object(llm, "direct_reply", slow),
            patch.object(calls, "SUGGEST_TIMEOUT_S", 0.05),
        ):
            await mic.on_text("Will you come at ten?", "en-IN", 100, 1500)
            await self.eventually(lambda: self.counts("suggestions"))
        self.assertEqual(self.counts("suggestions"), {("timeout", ""): 1})
        await asyncio.sleep(0.3)  # let the worker thread finish

    async def test_messages_by_type(self):
        ws = await self.open_page(await self.sign_up())
        await ws.send_json({"type": "set_voice", "mode": "default"})
        await ws.send_json({"type": "something_new"})
        await ws.send_str("not json")
        await ws.send_json({"type": "reply", "text": "x" * 501})
        await self.until(ws, "error")
        self.assertEqual(
            self.counts("ws_messages"),
            {("set_voice", ""): 1, ("unknown", ""): 1, ("malformed", ""): 1, ("invalid", ""): 1},
        )

    async def test_how_connections_end_and_how_many_are_open(self):
        user = await self.sign_up()
        ws = await self.open_page(user)
        self.assertEqual(self.store.current("pages_open"), 1)
        await ws.close()
        await self.eventually(lambda: self.counts("ws_closes"))
        self.assertEqual(self.counts("ws_closes"), {("normal", ""): 1})
        self.assertEqual(self.store.current("pages_open"), 0)

        pages = [await self.open_page(user) for _ in range(4)]  # the oldest gives way
        self.assertEqual(await self.closed_with(pages[0]), 4409)
        await self.eventually(lambda: ("server", "") in self.counts("ws_closes"))
        self.assertEqual(self.store.current("pages_open"), 3)

    async def test_requests_are_counted_by_area_and_status_class(self):
        await self.client.get("/healthz")
        await self.client.get("/ws")  # not signed in
        counts = self.counts("http_requests")
        self.assertEqual(counts[("health", "2xx")], 1)
        self.assertEqual(counts[("ws", "4xx")], 1)

    async def test_no_personal_data_reaches_the_measurements(self):
        user = await self.sign_up("private.person@example.com")
        ws, mic = await self.listening_page(user)
        await mic.on_text("My number is 9876543210", "hi-IN", 120, 2000)
        await ws.send_json({"type": "reply", "text": "Secret reply text"})
        await self.until(ws, "speak")
        await ws.send_json({"type": "end_call", "lang": "hi"})
        await self.until(ws, "summary")
        await ws.close()
        await self.eventually(lambda: self.counts("ws_closes"))

        for cells in self.store._minutes.values():
            for name, a, b in cells:
                series = SERIES[name]
                self.assertIn(a, (*series.a, telemetry.OTHER) if series.a else ("",))
                self.assertIn(b, (*series.b, telemetry.OTHER) if series.b else ("",))
        text = repr(self.store._minutes)
        for secret in ("private.person", "9876543210", "Secret", str(user["id"])):
            self.assertNotIn(secret, text)

    def names(self):
        return {name for cells in self.store._minutes.values() for name, _a, _b in cells}


class PhoneInstrumentationTest(PhoneTest):
    def setUp(self):
        super().setUp()
        self.store = TelemetryStore()
        patcher = patch.object(telemetry, "STORE", self.store)
        patcher.start()
        self.addCleanup(patcher.stop)

    def counts(self, name):
        return {dims: stats.count for dims, stats in self.store.summary(name, 60).items()}

    async def answer_and_end(self):
        page = await self.open_page(self.asha)
        await self.ring(ASHA_LINE)
        await self.until(page, "carrier")
        self.assertEqual(self.store.current("phone_calls_active"), 1)
        await page.send_json({"type": "end_call", "lang": "en"})
        await self.until(page, "summary")
        await self.settled()
        self.assertEqual(self.store.current("phone_calls_active"), 0)

    async def test_a_hangup_without_carrier_settings_is_skipped(self):
        await self.answer_and_end()
        self.assertEqual(self.counts("exotel_hangups"), {("skipped", ""): 1})
        self.assertNotIn(("exotel", "ok"), self.counts("provider_requests"))

    async def test_an_acknowledged_hangup(self):
        with (
            patch.object(exotel, "hangup_request", return_value=("https://x.invalid", {})),
            patch.object(exotel, "_post_hangup", return_value=200),
        ):
            await self.answer_and_end()
        self.assertEqual(self.counts("exotel_hangups"), {("ok", ""): 1})
        self.assertEqual(self.counts("provider_requests")[("exotel", "ok")], 1)
