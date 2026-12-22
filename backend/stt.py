"""Microphone (or the page's microphone) -> Prisma -> callback, per websocket.

The frame rules are the whole difficulty: exactly 1024 bytes, s16le mono, real
time cadence. Everything else is bookkeeping.

Two transports feed the same rules. `MicSession` reads a `sounddevice` mic on
this machine — the demo path. `BrowserMic` is fed whole 1024-byte frames by the
page in talk mode, where the phone is the microphone and the speaker
(`DECISIONS.md` D-004, amended). Both hand Prisma the same frame every 32 ms.
"""
import asyncio
import json
import logging
import time
import weakref

import websockets

from app.core import metrics, telemetry
from app.core.resilience import backoff
from gnani import KEY
from harness.phone_line import PhoneLine

URL = "wss://api.vachana.ai/stt/v3/stream"
BLOCK = 512                  # 512 samples * 2 bytes = 1024 bytes
FRAME_BYTES = BLOCK * 2
# The page starts sending before its Prisma socket has finished its handshake
# (~2 s on the Exotel trial), so the browser queue holds a few seconds of audio.
# It is bounded: past that, cadence matters more than a lost frame.
BROWSER_QUEUE_FRAMES = 128
SILENCE = b"\x00" * FRAME_BYTES

CONNECT_TIMEOUT_S = 10.0
MAX_RETRIES = 5
STABLE_AFTER_S = 30.0        # a connection this old earns a fresh set of retries
MIN_GAP = 0.75               # of a period: the closest two frames may be
MAX_LATE_S = 0.5             # after a longer stall, resume instead of catching up

log = logging.getLogger("app.stt")

_running = 0                 # sessions whose connection loop is alive
_live: "weakref.WeakSet[_Session]" = weakref.WeakSet()   # for the queue gauges


def _queued() -> list[int]:
    return [session._queue.qsize() for session in list(_live)]


# Read when /metrics is scraped, never on the audio path.
metrics.audio_queue_frames.set_function(lambda: sum(_queued()))
metrics.audio_queue_frames_max.set_function(lambda: max(_queued(), default=0))
_frames_received = metrics.audio_frames.labels("received")
_frames_dropped = metrics.audio_frames.labels("dropped")
_frames_sent = metrics.audio_frames.labels("sent")
_frames_gap = metrics.audio_frames.labels("gap")
_frames_muted = metrics.audio_frames.labels("muted")


def _sessions(change):
    global _running
    _running += change
    telemetry.record("stt_sessions", _running)


def headers(lang="indic-auto", rate=16000, telephony=False):
    vad = ({"x-vad-threshold": "0.72", "x-min-silence-ms": "450",
            "x-min-speech-ms": "200", "x-min-segment-ms": "200"} if telephony else
           {"x-vad-threshold": "0.55", "x-min-silence-ms": "350",
            "x-min-speech-ms": "100", "x-min-segment-ms": "120"})
    return {
        "x-api-key-id": KEY,
        "model": "prisma-v3.0",
        "language_code": lang,
        "format": "transcribe",
        "x-sample-rate": str(rate),
        "x-max-speech-s": "15",
        "keyterms": json.dumps(["पश्यन्ती", "divya"], ensure_ascii=True),
        **vad,
    }


class SpeechUnavailable(Exception):
    """The provider refused us for a reason that retrying cannot change."""


async def _connect(hdr):
    try:
        return await websockets.connect(URL, additional_headers=hdr, open_timeout=None,
                                        close_timeout=3)
    except websockets.InvalidStatus as exc:
        status = exc.response.status_code
        if 400 <= status < 500 and status not in (408, 429):
            raise SpeechUnavailable(f"HTTP {status}") from None
        raise


async def _open_prisma(lang, rate, telephony):
    """One Prisma socket, past its `connected` frame. Shared by both mics."""
    ws = await _connect(headers(lang, rate, telephony))
    try:
        await ws.recv()          # {"type":"connected", ...}
    except BaseException:
        ws.transport.abort()
        raise
    return ws


async def _read_transcripts(ws, on_text, stop):
    """Hand every final transcript to `on_text` until the socket ends."""
    async for msg in ws:
        if stop.is_set():
            break
        try:
            d = json.loads(msg)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        if d.get("type") == "transcript" and isinstance(d.get("text"), str) and d["text"]:
            await on_text(
                d["text"],
                d.get("detected_language_code"),
                int(d.get("latency") or 0),
                int(d.get("audio_duration_ms") or 0),
            )


class FrameParser:
    """Whatever the socket delivered -> whole 1024-byte Prisma frames.

    The page sends whole frames, but a websocket may split or coalesce a send,
    and a client bug can put two frames in one message. Buffering the bytes and
    yielding only complete frames means a partial frame never reaches Prisma and
    a short frame is never silently padded into the middle of the stream.
    The leftover is always under one frame, so this cannot grow without bound.
    """

    def __init__(self, size=FRAME_BYTES):
        self.size = size
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        self._buf.extend(data)
        out = []
        while len(self._buf) >= self.size:
            out.append(bytes(self._buf[:self.size]))
            del self._buf[:self.size]
        return out

    @property
    def pending(self) -> int:
        return len(self._buf)

    def reset(self):
        self._buf.clear()


def looks_unusable(text: str, audio_ms: int) -> bool:
    """True when a transcript is more likely a guess than a sentence.

    Three tells: no text, no words (punctuation only), or more words than the
    audio could hold. The last one catches Prisma inventing a sentence from
    noise — showing that to a deaf user is worse than asking them to repeat.
    """
    flat = (text or "").strip()
    if len(flat) <= 1:
        return True
    if not any(ch.isalnum() for ch in flat):
        return True
    return len(flat.split()) >= 4 and audio_ms < 400


class _Session:
    """Keeps one Prisma socket open for as long as the microphone is wanted.

    A dropped socket is reopened with growing, jittered delays. `on_state` hears
    about it: "reconnecting", then "ready" or, once the attempts are used up or
    the key is refused, "failed". After "failed" the session is finished.
    """

    def __init__(self, on_text, lang="indic-auto", rate=16000, telephony=False,
                 on_state=None):
        self.on_text = on_text
        self.on_state = on_state
        self.lang = lang
        self.rate = rate                  # capture rate
        self.telephony = telephony
        # A phone line is narrower: capture stays 16 kHz, the socket asks for
        # 8 kHz, and every frame goes through the streaming transform.
        self.send_rate = 8000 if telephony else rate
        self.phone = (PhoneLine(in_rate=rate, snr_db=10.0)
                      if telephony and rate != 8000 else None)
        # While we speak, the microphone hears our own speaker. Send silence
        # instead of audio so the app never transcribes itself.
        self.muted = False
        self.frames_in = 0           # whole frames captured
        self.frames_out = 0          # frames actually sent to Prisma
        self.gaps = 0                # ticks with no frame to send
        self.dropped = 0             # queued frames thrown away: the queue was full
        self._queue: asyncio.Queue[bytes] = asyncio.Queue(
            maxsize=BROWSER_QUEUE_FRAMES)
        self._task = None
        self._stop = asyncio.Event()
        self._settled = asyncio.Event()   # connected, or given up
        self._failed = False
        _live.add(self)

    async def start(self):
        self._task = asyncio.create_task(self._run())

    async def stop(self):
        self._stop.set()
        if self._task:
            self._task.cancel()
            await asyncio.wait([self._task])

    async def wait_ready(self, timeout: float) -> bool:
        """True once Prisma is listening; False if it failed or took too long."""
        try:
            await asyncio.wait_for(self._settled.wait(), timeout)
        except TimeoutError:
            return False
        return not self._failed

    def _enqueue(self, frame: bytes):
        self.frames_in += 1
        _frames_received.inc()
        if self._queue.full():
            self._queue.get_nowait()          # drop the oldest, keep time
            self.dropped += 1
            _frames_dropped.inc()
        self._queue.put_nowait(frame)

    async def _report(self, state: str):
        if self.on_state is None:
            return
        try:
            await self.on_state(state)
        except ConnectionError:
            pass                              # the page left; `stop` follows

    async def _deliver(self, *transcript):
        """One transcript that cannot be handled must not end the microphone."""
        try:
            await self.on_text(*transcript)
        except ConnectionError:
            pass
        except Exception:
            log.exception("stt.transcript_handler_failed")

    async def _run(self):
        # Counted here, not in start/stop: a session that gives up is dropped by
        # its call without being stopped.
        _sessions(+1)
        try:
            await self._connect_loop()
        finally:
            _sessions(-1)

    async def _connect_loop(self):
        loop = asyncio.get_running_loop()
        attempt = 0
        while not self._stop.is_set():
            opened_at = None
            try:
                async with asyncio.timeout(CONNECT_TIMEOUT_S):
                    ws = await _open_prisma(self.lang, self.send_rate,
                                            self.telephony)
                opened_at = loop.time()
                metrics.stt_connects.labels("ok").inc()
                telemetry.record("provider_requests", a="stt", b="ok")
                self._settled.set()
                await self._report("ready")
                try:
                    await self._stream(ws)
                finally:
                    await ws.close()
                reason = "closed by provider"
            except (OSError, TimeoutError, websockets.WebSocketException) as exc:
                reason = type(exc).__name__
                timed_out = isinstance(exc, TimeoutError)
            except Exception as exc:
                # A refused key or a missing device: trying again cannot help.
                detail = str(exc) if isinstance(exc, SpeechUnavailable) else ""
                await self._give_up(f"{type(exc).__name__} {detail}".strip())
                return
            if self._stop.is_set():
                return
            if opened_at is None:
                metrics.stt_connects.labels("failed").inc()
                outcome = "timeout" if timed_out else "failed"
                telemetry.record("provider_requests", a="stt", b=outcome)
            elif loop.time() - opened_at >= STABLE_AFTER_S:
                attempt = 0
            if attempt >= MAX_RETRIES:
                await self._give_up(reason)
                return
            log.warning("stt.reconnecting",
                        extra={"reason": reason, "attempt": attempt + 1})
            telemetry.record("stt_reconnects")
            await self._report("reconnecting")
            await asyncio.sleep(backoff(attempt, base=0.5))
            attempt += 1

    async def _give_up(self, reason: str):
        metrics.stt_connects.labels("gave_up").inc()
        telemetry.record("provider_requests", a="stt", b="gave_up")
        log.error("stt.failed", extra={"reason": reason})
        self._failed = True
        self._settled.set()
        await self._report("failed")

    async def _stream(self, ws):
        """Send audio and read transcripts until either side ends."""
        pump = asyncio.create_task(self._pump(ws))
        reader = asyncio.create_task(
            _read_transcripts(ws, self._deliver, self._stop))
        try:
            done, _ = await asyncio.wait(
                (pump, reader), return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            pump.cancel()
            reader.cancel()
            await asyncio.gather(pump, reader, return_exceptions=True)

    async def _send(self, ws, frame: bytes):
        if self.muted:
            frame = SILENCE
            _frames_muted.inc()
        started = time.perf_counter()
        for out in (frame,) if self.phone is None else self.phone.process(frame):
            await ws.send(out)
            self.frames_out += 1
        metrics.audio_send_seconds.inc(time.perf_counter() - started)

    async def _pump(self, ws):
        raise NotImplementedError


class MicSession(_Session):
    """This machine's microphone. The device itself keeps the cadence."""

    def available(self):
        """True only if PortAudio initialises *and* has an input device."""
        try:
            import sounddevice as sd

            sd.query_devices(kind="input")
            return True
        except Exception:
            return False

    async def _pump(self, ws):
        import sounddevice as sd

        loop = asyncio.get_running_loop()

        def on_audio(indata, frames, time_info, status):
            loop.call_soon_threadsafe(self._enqueue, bytes(indata))

        with sd.RawInputStream(samplerate=self.rate, channels=1, dtype="int16",
                               blocksize=BLOCK, callback=on_audio):
            while not self._stop.is_set():
                await self._send(ws, await self._queue.get())
                _frames_sent.inc()


class BrowserMic(_Session):
    """A Prisma session fed by the page instead of a device.

    Talk mode (`?mode=talk`) puts the microphone on the phone: the page captures
    16 kHz mono s16le, sends whole 1024-byte frames, and this forwards them at
    real-time cadence. There is no `sounddevice` here at all, so a headless or
    remote server works and the laptop is not the audio I/O.

    Cadence is re-created rather than inherited: a frame is sent every 32 ms
    from a bounded queue, silence fills a gap, and a burst on the wire never
    becomes a burst at Prisma. While `muted` (we are speaking) every frame is
    replaced by silence — the server half of D-005; the page mutes its own
    capture for the same window so the phone never hears itself.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.parser = FrameParser()

    def available(self):
        """The page provides the device, so there is nothing to probe here."""
        return True

    async def feed(self, data: bytes):
        """Accept bytes from the page; only whole frames are queued."""
        for frame in self.parser.feed(data):
            self._enqueue(frame)

    async def _pump(self, ws):
        """One frame per period on an absolute schedule.

        Sleeping a period after each send adds the timer's lateness every time,
        which ran 15% slow on Windows and let the transcript fall steadily
        behind the speaker. A late frame is made up by slightly shorter gaps,
        never by a burst.
        """
        loop = asyncio.get_running_loop()
        period = BLOCK / self.rate          # 32 ms of captured audio per frame
        due = loop.time()
        while not self._stop.is_set():
            try:
                frame = self._queue.get_nowait()
                _frames_sent.inc()
            except asyncio.QueueEmpty:
                frame = SILENCE
                self.gaps += 1
                _frames_gap.inc()
            sent_at = loop.time()
            await self._send(ws, frame)
            if sent_at - MAX_LATE_S > due + period:   # measured only; unchanged below
                metrics.audio_pump_resets.inc()
                metrics.audio_pump_skipped_ticks.inc(
                    int((sent_at - MAX_LATE_S - due - period) / period))
            due = max(due + period, sent_at - MAX_LATE_S)
            wake_at = max(due, sent_at + period * MIN_GAP)
            # Timers may fire a moment early, and the floor is the rule.
            while (delay := wake_at - loop.time()) > 0:  # noqa: ASYNC110
                await asyncio.sleep(delay)
