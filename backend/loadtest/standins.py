"""Stand-in speech recognition, speech synthesis and language model, in their own process.

    python -m loadtest.standins '<json settings>'     # prints "READY <port>"

Latency and failures are configurable and drawn from a seeded generator. Nothing here
talks to a real provider. Control endpoints let the orchestrator drop every speech
connection and read counts.
"""

from __future__ import annotations

import asyncio
import base64
import json
import random
import sys
from collections import Counter
from typing import Any

from aiohttp import WSMsgType, web

SILENCE_BYTES = 1024
MAGIC = b"MKR1"  # a marker frame: MAGIC, a 4-byte id, then a fixed pattern


def marker(n: int) -> bytes:
    """A 1024-byte audio frame that the stand-in answers with transcript number `n`."""
    return MAGIC + n.to_bytes(4, "big") + b"\x01\x02" * 508


def marker_id(frame: bytes) -> int | None:
    if len(frame) == SILENCE_BYTES and frame[:4] == MAGIC:
        return int.from_bytes(frame[4:8], "big")
    return None


MARKER = marker(0)
LINES = {
    "en": ("hello there, can you hear me", "en-IN"),
    "hi": ("कल 10 बजे आइए", "hi-IN"),
}


class StandIns:
    def __init__(self, settings: dict[str, Any]) -> None:
        self.settings = settings
        self.random = random.Random(settings.get("seed", 7))
        self.sockets: set[web.WebSocketResponse] = set()
        self.frames = 0
        self.counts: Counter[str] = Counter()
        self.lag_max = 0.0  # this process's own event-loop lag, since the last stats call

    def _fails(self, section: str) -> bool:
        rate = float((self.settings.get(section) or {}).get("failure_rate", 0))
        return rate > 0 and self.random.random() < rate

    def _delay(self, section: str) -> float:
        return float((self.settings.get(section) or {}).get("latency_ms", 0)) / 1000

    async def stt(self, request: web.Request) -> web.StreamResponse:
        self.counts["stt_connects"] += 1
        if self._fails("stt"):
            self.counts["stt_refused"] += 1
            raise web.HTTPServiceUnavailable()
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.sockets.add(ws)
        text, code = LINES[(self.settings.get("stt") or {}).get("language", "en")]
        delay = self._delay("stt")
        await ws.send_json({"type": "connected"})
        try:
            async for message in ws:
                self.frames += 1
                number = marker_id(message.data) if message.type == WSMsgType.BINARY else None
                if number is not None:
                    self.counts["markers"] += 1
                    # The marker's own number ends the line: the generator matches the
                    # transcript to the frame that caused it, and per-call translation
                    # caching never sees the same line twice.
                    payload = {
                        "type": "transcript",
                        "text": f"{text} {number}",
                        "audio_duration_ms": 900,
                        "detected_language_code": code,
                    }
                    if delay:
                        asyncio.get_running_loop().call_later(delay, _later, ws, payload)
                    else:
                        await ws.send_json(payload)
        finally:
            self.sockets.discard(ws)
        return ws

    async def tts(self, request: web.Request) -> web.StreamResponse:
        await request.read()
        self.counts["tts_requests"] += 1
        if self._fails("tts"):
            self.counts["tts_failed"] += 1
            raise web.HTTPInternalServerError()
        await asyncio.sleep(self._delay("tts"))
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        audio = base64.b64encode(b"\x01\x00" * 1600).decode()
        try:
            for _ in range(10):
                await response.write(f"data: {json.dumps({'audio': audio})}\n\n".encode())
                await asyncio.sleep(0.02)
            await response.write(b'data: {"is_final": true}\n\n')
        except ConnectionResetError:
            self.counts["tts_abandoned"] += 1  # the server stopped listening: a newer reply
        return response

    async def chat(self, request: web.Request) -> web.Response:
        body = await request.json()
        system = next((m["content"] for m in body.get("messages", []) if m["role"] == "system"), "")
        kind = "suggest" if "suggest ONE reply" in system else "other"
        self.counts[f"llm_{kind}"] += 1
        await asyncio.sleep(self._delay("llm"))
        if self._fails("llm"):
            self.counts["llm_failed"] += 1
            raise web.HTTPInternalServerError()
        content = '["ठीक है"]' if kind == "suggest" else '{"summary": "Stand-in summary."}'
        return web.json_response(
            {
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            }
        )

    async def drop(self, _request: web.Request) -> web.Response:
        sockets = list(self.sockets)
        await asyncio.gather(*(ws.close() for ws in sockets), return_exceptions=True)
        self.counts["drops"] += 1
        return web.json_response({"dropped": len(sockets)})

    async def stats(self, _request: web.Request) -> web.Response:
        lag, self.lag_max = self.lag_max, 0.0
        return web.json_response(
            {
                "frames": self.frames,
                "open_stt": len(self.sockets),
                "counts": dict(self.counts),
                "lag_max_ms": round(lag * 1000, 1),
            }
        )

    async def watch_lag(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            started = loop.time()
            await asyncio.sleep(0.1)
            self.lag_max = max(self.lag_max, loop.time() - started - 0.1)

    def app(self) -> web.Application:
        app = web.Application(client_max_size=1024 * 1024)
        app.router.add_get("/stt", self.stt)
        app.router.add_post("/api/v1/tts/sse", self.tts)
        app.router.add_post("/v1/chat/completions", self.chat)
        app.router.add_post("/control/drop", self.drop)
        app.router.add_get("/control/stats", self.stats)
        return app


def _later(ws: web.WebSocketResponse, payload: dict[str, Any]) -> None:
    asyncio.ensure_future(_send(ws, payload))


async def _send(ws: web.WebSocketResponse, payload: dict[str, Any]) -> None:
    if not ws.closed:
        try:
            await ws.send_json(payload)
        except ConnectionError:
            pass


async def main(settings: dict[str, Any]) -> None:
    standins = StandIns(settings)
    runner = web.AppRunner(standins.app(), access_log=None)
    lag = asyncio.create_task(standins.watch_lag())  # noqa: F841 - runs for the process
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    print(f"READY {runner.addresses[0][1]}", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main(json.loads(sys.argv[1])))
