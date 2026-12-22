"""Audio forwarding counters: every frame accounted for, across concurrent sessions."""

import asyncio
import gc
import time
import unittest

from prometheus_client import REGISTRY

import stt
from app.core import metrics


def frames(stage: str) -> float:
    return REGISTRY.get_sample_value("audio_frames_total", {"stage": stage}) or 0.0


def counter(name: str) -> float:
    return REGISTRY.get_sample_value(name) or 0.0


class FakeSocket:
    """The provider side: accepts frames instantly, or stalls once on purpose."""

    def __init__(self, stall_at: int | None = None, stall_s: float = 0.0) -> None:
        self.received = 0
        self.stall_at, self.stall_s = stall_at, stall_s

    async def send(self, _frame: bytes) -> None:
        self.received += 1
        if self.received == self.stall_at:
            time.sleep(self.stall_s)  # noqa: ASYNC251 - blocking the loop is the point


async def pump_for(mic: stt.BrowserMic, ws: FakeSocket, seconds: float) -> None:
    task = asyncio.create_task(mic._pump(ws))
    await asyncio.sleep(seconds)
    mic._stop.set()
    await asyncio.wait_for(task, 2)


class AudioFrameCounterTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        gc.collect()  # sessions of earlier tests leave the live set
        self.before = {stage: frames(stage) for stage in metrics.AUDIO_STAGES}

    def delta(self, stage: str) -> float:
        return frames(stage) - self.before[stage]

    async def test_counts_match_every_session_under_concurrency(self) -> None:
        sessions = [stt.BrowserMic(lambda *_: None) for _ in range(20)]
        sockets = [FakeSocket() for _ in sessions]
        for n, mic in enumerate(sessions):
            mic.muted = n % 2 == 1  # half are speaking: their frames become silence
            await mic.feed(bytes(stt.FRAME_BYTES * 300))  # more than the queue holds
        await asyncio.gather(
            *(pump_for(mic, ws, 0.3) for mic, ws in zip(sessions, sockets, strict=True))
        )
        received = sum(mic.frames_in for mic in sessions)
        dropped = sum(mic.dropped for mic in sessions)
        queued = sum(mic._queue.qsize() for mic in sessions)
        gaps = sum(mic.gaps for mic in sessions)
        out = sum(mic.frames_out for mic in sessions)
        self.assertEqual(received, 20 * 300)
        self.assertEqual(dropped, 20 * (300 - stt.BROWSER_QUEUE_FRAMES))
        self.assertEqual(self.delta("received"), received)
        self.assertEqual(self.delta("dropped"), dropped)
        # Every frame accepted was sent, dropped, or is still waiting.
        self.assertEqual(self.delta("sent"), received - dropped - queued)
        self.assertEqual(self.delta("gap"), gaps)
        self.assertEqual(self.delta("sent") + self.delta("gap"), out)
        self.assertEqual(sum(ws.received for ws in sockets), out)
        muted_out = sum(mic.frames_out for n, mic in enumerate(sessions) if n % 2 == 1)
        self.assertEqual(self.delta("muted"), muted_out)
        self.assertGreater(self.delta("sent"), 0)

    async def test_send_time_is_counted(self) -> None:
        before = counter("audio_send_seconds_total")
        mic = stt.BrowserMic(lambda *_: None)
        await pump_for(mic, FakeSocket(), 0.1)
        self.assertGreater(counter("audio_send_seconds_total"), before)

    async def test_a_long_stall_counts_a_schedule_reset(self) -> None:
        resets = counter("audio_pump_resets_total")
        skipped = counter("audio_pump_skipped_ticks_total")
        mic = stt.BrowserMic(lambda *_: None)
        # The third send holds the loop for 0.8 s, past MAX_LATE_S (0.5 s).
        await pump_for(mic, FakeSocket(stall_at=3, stall_s=0.8), 1.2)
        self.assertGreaterEqual(counter("audio_pump_resets_total") - resets, 1)
        # About (0.8 - 0.5) / 0.032 ≈ 9 slots given up; allow for timer granularity.
        self.assertGreaterEqual(counter("audio_pump_skipped_ticks_total") - skipped, 4)

    async def test_queue_gauges_are_read_at_scrape_time(self) -> None:
        def gauge(name: str) -> float:
            return REGISTRY.get_sample_value(name) or 0.0

        base_total = gauge("audio_queue_frames")
        first, second = stt.BrowserMic(lambda *_: None), stt.BrowserMic(lambda *_: None)
        await first.feed(bytes(stt.FRAME_BYTES * 5))
        await second.feed(bytes(stt.FRAME_BYTES * 9))
        self.assertEqual(gauge("audio_queue_frames") - base_total, 14)
        self.assertGreaterEqual(gauge("audio_queue_frames_max"), 9)
        del first, second
        gc.collect()
        self.assertEqual(gauge("audio_queue_frames"), base_total)


class AudioMetricLabelsTest(unittest.TestCase):
    def test_only_fixed_stages(self) -> None:
        for family in REGISTRY.collect():
            if family.name.startswith("audio_"):
                for sample in family.samples:
                    self.assertLessEqual(set(sample.labels), {"stage"}, family.name)
                    if "stage" in sample.labels:
                        self.assertIn(sample.labels["stage"], metrics.AUDIO_STAGES)


if __name__ == "__main__":
    unittest.main()
