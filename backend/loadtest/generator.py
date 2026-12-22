"""Load generator: simulated talk-mode pages in a process of their own.

    python -m loadtest.generator < plan.json     # prints one JSON result line

Each page connects with its own token, starts listening, streams 32 ms audio
frames in real time, sends a numbered marker frame every three seconds (the
stand-in answers with a transcript ending in that number) and asks for a spoken
reply every three seconds.

Every event is kept with its time, in seconds after `t0`, so the orchestrator
can show how a run changes over time. A transcript is matched to the marker
whose number it carries, however late it arrives; a marker with no transcript
is lost. Raw timings are in seconds.

All processes share one timeline: `t0` is a wall-clock time (time.time()), and
event times such as the provider drop are seconds after it.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import sys
import time
from collections import Counter
from typing import Any

import aiohttp

from loadtest.standins import marker

FRAME_S = 0.032
SILENCE = bytes(1024)
MARK_EVERY = 94  # frames: about three seconds
READY_TIMEOUT_S = 20
RECONNECT_BACKOFF_S = (0.2, 0.4, 0.8, 1.6, 2.0)
LAG_INTERVAL_S = 0.1
TRAILING_NUMBER = re.compile(r"(\d+)\s*$")


def rel(t0: float) -> float:
    return round(time.time() - t0, 3)


class Stats:
    """Everything the pages of this generator measured, as timed events."""

    def __init__(self, t0: float) -> None:
        self.t0 = t0
        # [time after t0, latency]: when it happened (or, for transcripts, when its
        # marker was sent), and how long it took.
        self.events: dict[str, list[list[float]]] = {
            "admission": [],
            "transcript": [],
            "first_audio": [],
            "suggestion": [],
            "translation": [],
            "recovery": [],
            "storm_reconnect": [],
        }
        self.markers_sent: list[float] = []  # times after t0
        self.unmatched_transcripts = 0  # a transcript with no marker of this page's
        self.duplicate_transcripts = 0
        self.errors: Counter[str] = Counter()
        self.translation: Counter[str] = Counter()
        self.frames_sent = 0
        self.frames_expected = 0.0
        self.recovered = 0
        self.storm_failed = 0
        self.sessions_opened = 0
        self.sessions_failed = 0
        self.lag: list[list[float]] = []  # [time after t0, this process's loop lag]

    def add(self, name: str, at: float, seconds: float) -> None:
        self.events[name].append([round(at - self.t0, 3), round(seconds, 4)])


class Page:
    def __init__(self, n: int, plan: dict[str, Any], stats: Stats, http: aiohttp.ClientSession):
        self.n, self.plan, self.stats, self.http = n, plan, stats, http
        self.token = plan["tokens"][n]
        self.ws: aiohttp.ClientWebSocketResponse | None = None
        self.reader: asyncio.Task[None] | None = None
        self.ready = asyncio.Event()
        self.markers: dict[int, tuple[float, float]] = {}  # id -> (wall time, perf time)
        self.next_marker = n * 10_000_000  # ids unique across the pages of a run
        self.replied_at = 0.0
        self.transcript_at: dict[int, float] = {}
        self.suggest_from = 0.0
        self.recovered_at: float | None = None
        self.expect_close = False

    async def connect(self) -> float:
        """Connect and start listening; returns how long admission took."""
        started = time.perf_counter()
        self.ready = asyncio.Event()
        self.expect_close = False
        self.ws = await self.http.ws_connect(
            f"{self.plan['server']}/ws?mode=talk",
            headers={"Authorization": f"Bearer {self.token}"},
            heartbeat=None,
            max_msg_size=4 * 1024 * 1024,
        )
        self.reader = asyncio.create_task(self._read(self.ws))
        if self.plan.get("translation"):
            await self.ws.send_json(
                {"type": "set_translation", "enabled": True, "target": self.plan["target"]}
            )
        await self.ws.send_json({"type": "start_capture"})
        await asyncio.wait_for(self.ready.wait(), READY_TIMEOUT_S)
        return time.perf_counter() - started

    def _transcript(self, event: dict[str, Any], now: float) -> None:
        found = TRAILING_NUMBER.search(str(event.get("text", "")))
        sent = self.markers.pop(int(found.group(1)), None) if found else None
        if sent is None:
            if found and int(found.group(1)) // 10_000_000 == self.n:
                self.stats.duplicate_transcripts += 1
            else:
                self.stats.unmatched_transcripts += 1
            return
        wall, perf = sent
        self.stats.add("transcript", wall, now - perf)

    async def _read(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        stats = self.stats
        async for message in ws:
            if message.type != aiohttp.WSMsgType.TEXT:
                continue
            event = json.loads(message.data)
            now = time.perf_counter()
            match event.get("type"):
                case "capture":
                    if event.get("state") == "ready":
                        self.ready.set()
                    elif event.get("state") == "error":
                        stats.errors["capture_error"] += 1
                case "transcript":
                    self._transcript(event, now)
                    self.transcript_at[event.get("id", 0)] = now
                    self.suggest_from = now
                case "suggest" if self.suggest_from:
                    stats.add("suggestion", time.time(), now - self.suggest_from)
                    self.suggest_from = 0.0
                case "translation":
                    status = str(event.get("status"))
                    stats.translation[status] += 1
                    sent = self.transcript_at.pop(event.get("line_id", -1), None)
                    if sent is not None and status == "ok":
                        stats.add("translation", time.time(), now - sent)
                case "audio" if self.replied_at and event.get("data"):
                    stats.add("first_audio", time.time(), now - self.replied_at)
                    self.replied_at = 0.0
                case "stt":
                    if event.get("state") == "ready":
                        self.recovered_at = time.time()
                    elif event.get("state") == "failed":
                        stats.errors["stt_failed"] += 1
                case "error":
                    stats.errors[f"error:{event.get('code', 'unknown')}"] += 1
        if not self.expect_close:
            self.stats.errors["closed_by_server"] += 1
        self.ready.set()  # never leave a waiter hanging

    async def close(self) -> None:
        self.expect_close = True
        if self.ws is not None:
            await self.ws.close()
        if self.reader is not None:
            await asyncio.gather(self.reader, return_exceptions=True)

    async def reconnect(self, deadline: float) -> None:
        """Hang up and connect again, retrying with backoff until the deadline."""
        started, wall = time.perf_counter(), time.time()
        await self.close()
        for attempt in range(1000):
            if time.time() >= deadline:
                break
            try:
                await self.connect()
                self.stats.add("storm_reconnect", wall, time.perf_counter() - started)
                return
            except (aiohttp.ClientError, TimeoutError, OSError):
                self.stats.errors["reconnect_attempt_failed"] += 1
                await self.close()
                await asyncio.sleep(RECONNECT_BACKOFF_S[min(attempt, len(RECONNECT_BACKOFF_S) - 1)])
        self.stats.storm_failed += 1
        self.ws = None

    async def run(self, start: float, end: float, storm_at: float | None) -> None:
        """Connect at `start`, talk until `end` (wall clock), reconnect at `storm_at`."""
        await asyncio.sleep(max(0.0, start - time.time()))
        try:
            wall = time.time()
            self.stats.add("admission", wall, await self.connect())
            self.stats.sessions_opened += 1
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            self.stats.sessions_failed += 1
            self.stats.errors[f"connect:{type(exc).__name__}"] += 1
            await self.close()
            return
        talked_from, sent = time.perf_counter(), 0
        while (now := time.time()) < end:
            if storm_at is not None and now >= storm_at:
                storm_at = None
                gap = time.perf_counter()
                await self.reconnect(end)
                if self.ws is None:
                    break
                talked_from += time.perf_counter() - gap  # pace counts connected time only
                sent = int((time.perf_counter() - talked_from) / FRAME_S)
            elapsed = time.perf_counter() - talked_from
            ws = self.ws
            if ws is None or ws.closed:
                break
            try:
                while sent * FRAME_S <= elapsed:
                    if sent % MARK_EVERY == 31:
                        number = self.next_marker
                        self.next_marker += 1
                        self.markers[number] = (time.time(), time.perf_counter())
                        self.stats.markers_sent.append(rel(self.stats.t0))
                        frame = marker(number)
                    else:
                        frame = SILENCE
                    await ws.send_bytes(frame)
                    sent += 1
                    self.stats.frames_sent += 1
                    if sent % MARK_EVERY == 63:
                        self.replied_at = time.perf_counter()
                        await ws.send_json({"type": "reply", "text": f"reply {self.n} {sent}"})
            except (ConnectionError, aiohttp.ClientError):
                self.stats.errors["send_failed"] += 1
                break
            await asyncio.sleep(0.008)
        self.stats.frames_expected += (time.perf_counter() - talked_from) / FRAME_S
        await self.close()


async def watch_lag(stats: Stats, stop: asyncio.Event) -> None:
    """This process's own loop lag: a busy generator would understate the server."""
    loop = asyncio.get_running_loop()
    while not stop.is_set():
        started = loop.time()
        await asyncio.sleep(LAG_INTERVAL_S)
        stats.lag.append([rel(stats.t0), round(loop.time() - started - LAG_INTERVAL_S, 4)])


async def run(plan: dict[str, Any]) -> dict[str, Any]:
    count = len(plan["tokens"])
    t0, ramp = float(plan["t0"]), float(plan["ramp_s"])
    stats = Stats(t0)
    end = t0 + ramp + float(plan["duration_s"])
    storm = plan.get("storm")
    rng = random.Random(plan.get("seed", 7))
    drop_at = plan.get("drop_at_s")
    cpu_started, wall_started = time.process_time(), time.perf_counter()
    stop = asyncio.Event()
    lag = asyncio.create_task(watch_lag(stats, stop))
    connector = aiohttp.TCPConnector(limit=0)
    async with aiohttp.ClientSession(connector=connector) as http:
        pages = [Page(n, plan, stats, http) for n in range(count)]
        storms = [
            None if storm is None else t0 + storm["at_s"] + rng.uniform(0, storm["jitter_s"])
            for _ in pages
        ]
        await asyncio.gather(
            *(
                page.run(t0 + (ramp * n / count if count else 0), end, storms[n])
                for n, page in enumerate(pages)
            )
        )
    stop.set()
    await lag
    wall = time.perf_counter() - wall_started
    if drop_at is not None:
        dropped = t0 + float(drop_at)
        for page in pages:
            if page.recovered_at is not None and page.recovered_at >= dropped:
                stats.events["recovery"].append(
                    [round(drop_at, 3), round(page.recovered_at - dropped, 4)]
                )
                stats.recovered += 1
    lost = sorted(round(wall_t - t0, 3) for page in pages for wall_t, _ in page.markers.values())
    return {
        "generator": plan.get("id", 0),
        "sessions": count,
        "sessions_opened": stats.sessions_opened,
        "sessions_failed": stats.sessions_failed,
        "events": stats.events,
        "markers_sent": stats.markers_sent,
        "markers_lost": lost,  # send times of markers that never got a transcript
        "unmatched_transcripts": stats.unmatched_transcripts,
        "duplicate_transcripts": stats.duplicate_transcripts,
        "lag": stats.lag,
        "errors": dict(stats.errors),
        "translation": dict(stats.translation),
        "frames_sent": stats.frames_sent,
        "frames_expected": round(stats.frames_expected, 1),
        "recovered": stats.recovered,
        "storm_failed": stats.storm_failed,
        "cpu_pct": round((time.process_time() - cpu_started) / wall * 100, 1) if wall else None,
    }


def main() -> None:
    plan = json.loads(sys.stdin.read())  # stdin: a hundred tokens overflow a command line
    print(json.dumps(asyncio.run(run(plan))), flush=True)


if __name__ == "__main__":
    main()
