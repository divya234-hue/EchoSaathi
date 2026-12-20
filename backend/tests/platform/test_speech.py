"""The speech session against a real local WebSocket server, and against failures."""

import asyncio
import json
import unittest
from http import HTTPStatus
from unittest.mock import patch

import websockets

import stt


class Provider:
    """A tiny Prisma: counts connections and can refuse or drop them."""

    def __init__(self):
        self.connections = 0
        self.refuse_with = None
        self.drop_after_transcript = False
        self.audio = 0

    def admit(self, connection, _request):
        if self.refuse_with:
            self.connections += 1
            return connection.respond(self.refuse_with, "")
        return None

    async def talk(self, ws):
        self.connections += 1
        await ws.send('{"type":"connected"}')
        for junk in ("not json", "[]", '{"type":"transcript","text":7}'):
            await ws.send(junk)
        text = f"line {self.connections}"
        await ws.send(json.dumps({"type": "transcript", "text": text, "latency": 5}))
        if self.drop_after_transcript:
            return
        async for frame in ws:
            self.audio += len(frame)


class SessionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.provider = Provider()
        self.server = await websockets.serve(
            self.provider.talk, "127.0.0.1", 0, process_request=self.provider.admit
        )
        self.addAsyncCleanup(self.server.wait_closed)
        self.addCleanup(self.server.close)
        port = self.server.sockets[0].getsockname()[1]
        for patcher in (
            patch.object(stt, "URL", f"ws://127.0.0.1:{port}"),
            patch.object(stt, "backoff", lambda *_, **__: 0.01),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.states, self.lines = [], []

    async def mic(self, on_text=None):
        async def keep(text, *_):
            self.lines.append(text)

        async def state(value):
            self.states.append(value)

        mic = stt.BrowserMic(on_text or keep, on_state=state)
        self.addAsyncCleanup(mic.stop)
        await mic.start()
        return mic

    async def eventually(self, condition):
        async with asyncio.timeout(10):
            while not condition():
                await asyncio.sleep(0.01)

    async def test_it_connects_transcribes_and_streams(self):
        mic = await self.mic()
        self.assertTrue(await mic.wait_ready(5))
        await self.eventually(lambda: self.lines and self.provider.audio >= 1024)
        self.assertEqual((self.lines, self.states), (["line 1"], ["ready"]))

    async def test_a_dropped_connection_is_reopened(self):
        self.provider.drop_after_transcript = True
        await self.mic()
        await self.eventually(lambda: "line 2" in self.lines)
        self.assertEqual(self.states[:3], ["ready", "reconnecting", "ready"])

    async def test_a_refused_key_is_not_retried(self):
        self.provider.refuse_with = HTTPStatus.UNAUTHORIZED
        mic = await self.mic()
        self.assertFalse(await mic.wait_ready(5))
        self.assertEqual((self.provider.connections, self.states), (1, ["failed"]))

    async def test_it_gives_up_after_a_limited_number_of_attempts(self):
        self.provider.refuse_with = HTTPStatus.SERVICE_UNAVAILABLE
        mic = await self.mic()
        self.assertFalse(await mic.wait_ready(20))
        self.assertEqual(self.provider.connections, 1 + stt.MAX_RETRIES)
        self.assertEqual(self.states[-1], "failed")

    async def test_a_hanging_provider_times_out(self):
        async def hang(*_):
            await asyncio.Event().wait()

        with (
            patch.object(stt, "_open_prisma", hang),
            patch.object(stt, "CONNECT_TIMEOUT_S", 0.02),
        ):
            mic = await self.mic()
            self.assertFalse(await mic.wait_ready(5))

    async def test_waiting_is_bounded(self):
        mic = stt.BrowserMic(lambda *_: None)
        self.assertFalse(await mic.wait_ready(0.01))

    async def test_a_failing_handler_does_not_stop_listening(self):
        async def broken(*_):
            raise RuntimeError("bug")

        with self.assertLogs("app.stt", "ERROR"):
            mic = await self.mic(broken)
            await mic.wait_ready(5)
            await self.eventually(lambda: self.provider.audio >= 1024)
        self.assertEqual(self.states, ["ready"])
