"""Concurrent talk-mode calls against a real server process and stand-in providers.

    uv run python loadtest/run.py                        # 1, 10, 25 and 50 calls
    uv run python loadtest/run.py --calls 25 --seconds 30

Measures what this server adds: audio pacing, transcript delivery, time to the
first audio of a reply, recovery when the speech provider drops everyone, and
whether anything is left behind afterwards. Real provider latency is not included.
"""

import argparse
import asyncio
import base64
import json
import os
import platform
import re
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import aiohttp
from aiohttp import web

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

FRAME_S = 0.032
SILENCE, MARKER = bytes(1024), b"\x01\x02" * 512
METRICS_TOKEN = "loadtest"
PORT = 18080


def serve(provider: str) -> None:
    """Child process: the real app, with only the provider addresses changed."""
    import stt
    import tts
    from app.core.config import Settings
    from app.main import make_app

    stt.URL = provider.replace("http", "ws") + "/stt"
    tts.BASE = provider
    tts.CACHE_DIR = tempfile.mkdtemp()
    web.run_app(
        make_app(Settings.from_env()), host="127.0.0.1", port=PORT, print=None, access_log=None
    )


class Provider:
    """Echoes a transcript for each marker frame and a second of audio per reply."""

    def __init__(self) -> None:
        self.sockets: set[web.WebSocketResponse] = set()
        self.frames = 0

    async def stt(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.sockets.add(ws)
        await ws.send_json({"type": "connected"})
        async for message in ws:
            self.frames += 1
            if message.data == MARKER:
                await ws.send_json(
                    {"type": "transcript", "text": "hello there", "audio_duration_ms": 900}
                )
        self.sockets.discard(ws)
        return ws

    async def tts(self, request: web.Request) -> web.StreamResponse:
        await request.read()
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        audio = base64.b64encode(b"\x01\x00" * 1600).decode()
        for _ in range(10):
            await response.write(f"data: {json.dumps({'audio': audio})}\n\n".encode())
            await asyncio.sleep(0.02)
        await response.write(b'data: {"is_final": true}\n\n')
        return response

    async def start(self) -> str:
        app = web.Application()
        app.router.add_get("/stt", self.stt)
        app.router.add_post("/api/v1/tts/sse", self.tts)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        return f"http://127.0.0.1:{runner.addresses[0][1]}"


class Caller:
    def __init__(self, http: aiohttp.ClientSession, token: str) -> None:
        self.http, self.token = http, token
        self.transcripts: list[float] = []
        self.first_audio: list[float] = []
        self.recovered_at: float | None = None
        self.errors = 0
        self._marked_at = self._replied_at = 0.0
        self.ready = asyncio.Event()

    async def open(self) -> None:
        self.ws = await self.http.ws_connect(
            f"http://127.0.0.1:{PORT}/ws?mode=talk",
            headers={"Authorization": f"Bearer {self.token}"},
        )
        self._reader = asyncio.create_task(self._read())
        await self.ws.send_json({"type": "start_capture"})
        await asyncio.wait_for(self.ready.wait(), 20)

    async def _read(self) -> None:
        async for message in self.ws:
            event = json.loads(message.data)
            match event["type"]:
                case "capture":
                    self.ready.set()
                    self.errors += event["state"] == "error"
                case "transcript" if self._marked_at:
                    self.transcripts.append(time.perf_counter() - self._marked_at)
                    self._marked_at = 0.0
                case "audio" if self._replied_at:
                    self.first_audio.append(time.perf_counter() - self._replied_at)
                    self._replied_at = 0.0
                case "stt" if event["state"] == "ready":
                    self.recovered_at = time.perf_counter()
                case "error":
                    self.errors += 1

    async def talk(self, seconds: float, offset: float) -> None:
        await asyncio.sleep(offset)
        started, sent = time.perf_counter(), 0
        while (elapsed := time.perf_counter() - started) < seconds:
            while sent * FRAME_S <= elapsed:
                marker = sent % 94 == 31  # every three seconds
                if marker:
                    self._marked_at = time.perf_counter()
                await self.ws.send_bytes(MARKER if marker else SILENCE)
                sent += 1
                if sent % 94 == 63:
                    self._replied_at = time.perf_counter()
                    await self.ws.send_json({"type": "reply", "text": f"reply {id(self)} {sent}"})
            await asyncio.sleep(0.008)

    async def close(self) -> None:
        await self.ws.close()
        await self._reader


def ms(values: list[float]) -> str:
    if not values:
        return "none"
    ordered = sorted(values)
    p95 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]
    return f"p50 {statistics.median(ordered) * 1000:.0f} ms, p95 {p95 * 1000:.0f} ms"


async def gauge(http: aiohttp.ClientSession, name: str) -> float:
    headers = {"Authorization": f"Bearer {METRICS_TOKEN}"}
    async with http.get(f"http://127.0.0.1:{PORT}/metrics", headers=headers) as response:
        found = re.search(rf"^{re.escape(name)} (\S+)$", await response.text(), re.M)
    return float(found.group(1)) if found else 0.0


async def round_of(
    count: int, seconds: float, http: aiohttp.ClientSession, provider: Provider, tokens: list[str]
) -> None:
    callers = [Caller(http, token) for token in tokens[:count]]
    started = time.perf_counter()
    await asyncio.gather(*(caller.open() for caller in callers))
    opened = time.perf_counter() - started
    before, at = provider.frames, time.perf_counter()
    await asyncio.gather(*(c.talk(seconds, offset=i * 3 / count) for i, c in enumerate(callers)))
    expected = (time.perf_counter() - at) / FRAME_S * count
    pace = (provider.frames - before) / expected * 100

    dropped_at = time.perf_counter()
    await asyncio.gather(*(socket.close() for socket in list(provider.sockets)))
    for _ in range(200):
        if all(c.recovered_at for c in callers):
            break
        await asyncio.sleep(0.05)
    recovery = [c.recovered_at - dropped_at for c in callers if c.recovered_at]
    errors = sum(c.errors for c in callers)
    await asyncio.gather(*(c.close() for c in callers))
    await asyncio.sleep(2)
    left = await gauge(http, 'ws_connections{kind="page"}')

    transcripts = [t for c in callers for t in c.transcripts]
    audio = [t for c in callers for t in c.first_audio]
    print(f"\n{count} concurrent calls, one user each, {seconds:.0f} s of speech")
    print(f"  all listening after  {opened:.2f} s")
    print(f"  audio pace           {pace:.1f}% of real time")
    print(f"  transcript delivery  {ms(transcripts)} ({len(transcripts)} lines)")
    print(f"  first reply audio    {ms(audio)} ({len(audio)} replies)")
    print(f"  provider drop        {len(recovery)}/{count} recovered, {ms(recovery)}")
    print(
        f"  errors {errors}; after hanging up: {left:.0f} pages, "
        f"{len(provider.sockets)} provider connections"
    )


async def main(counts: list[int], seconds: float) -> None:
    from app.core.config import Settings
    from app.db.engine import Database
    from app.services.auth import AuthService

    provider = Provider()
    address = await provider.start()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        env = os.environ | {
            "GNANI_API_KEY": "loadtest",
            "LLM_API_KEY": "",
            "JWT_SECRET": "loadtest" * 4,
            "AUTH_REQUIRED": "1",
            "METRICS_TOKEN": METRICS_TOKEN,
            "DATABASE_URL": f"sqlite:///{Path(folder).as_posix()}/load.db",
        }
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=BACKEND,
            env=env,
            check=True,
            capture_output=True,
        )
        settings = Settings.from_env(env)
        database = Database(settings.database_url)
        auth = AuthService(database, settings)
        tokens = [
            (await auth.register(f"u{n}@example.com", "load test password")).access_token
            for n in range(max(counts))
        ]
        await database.close()
        child = subprocess.Popen(
            [sys.executable, __file__, "--serve", address], cwd=BACKEND, env=env
        )
        try:
            print(
                f"{platform.system()} {platform.release()}, {os.cpu_count()} logical CPUs, "
                f"Python {platform.python_version()}; load and server on this machine"
            )
            connector = aiohttp.TCPConnector(limit=0)
            async with aiohttp.ClientSession(connector=connector) as http:
                for _ in range(100):
                    try:
                        async with http.get(f"http://127.0.0.1:{PORT}/readyz") as response:
                            if response.status == 200:
                                break
                    except aiohttp.ClientConnectionError:
                        pass
                    await asyncio.sleep(0.1)
                else:
                    raise SystemExit("The server did not start.")
                for count in counts:
                    await round_of(count, seconds, http, provider, tokens)
        finally:
            child.terminate()
            child.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Load test with stand-in providers")
    parser.add_argument("--calls", type=int, nargs="+", default=[1, 10, 25, 50])
    parser.add_argument("--seconds", type=float, default=20)
    parser.add_argument("--serve", help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.serve:
        serve(options.serve)
    else:
        asyncio.run(main(options.calls, options.seconds))
