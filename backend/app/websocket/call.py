"""One page's conversation: who is listening, what was said, what is spoken."""

import asyncio
import base64
import logging
import time
import uuid
from collections import deque
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from aiohttp import web

import chips
import llm
import tts
from app.core import metrics, telemetry
from app.core.telemetry import elapsed_ms
from app.services.history import FinishedCall, HistoryService
from app.services.translation import TranslationService
from app.websocket import summary as cards
from app.websocket.protocol import CLOSE_CODES
from app.websocket.registry import owner_key
from app.websocket.translation import LineTranslator
from stt import BrowserMic, MicSession, looks_unusable

log = logging.getLogger(__name__)

MODE_SERVER = "server"
MODE_TALK = "talk"

# Suggestions and the better summary are extras: a slow model may not hold a call open.
SUGGEST_TIMEOUT_S = 6.0
SUMMARY_LLM_TIMEOUT_S = 8.0
CONTEXT_LINES = 3

STT_READY_TIMEOUT_S = 15.0
SEND_TIMEOUT_S = 10.0
CLOSE_TIMEOUT_S = 3.0
MAX_PENDING_REPLIES = 3
REMEMBERED_REPLY_IDS = 50
MAX_LINES = 2000  # a very long call keeps its latest lines


@dataclass(frozen=True)
class CallOptions:
    """What a page is allowed to do, decided when it connects."""

    mode: str = MODE_SERVER
    phone_line: bool = False
    summary_llm: bool = True
    user_id: uuid.UUID | None = None
    session_id: uuid.UUID | None = None
    history: HistoryService | None = None
    translation: TranslationService | None = None


@dataclass(frozen=True)
class _Finished:
    """A call that has ended, separated from whatever the page does next."""

    seq: int
    started_at: float
    lines: list[dict[str, Any]]
    channel: str


def server_microphone_available(on_text: Callable[..., Any]) -> bool:
    return bool(MicSession(on_text).available())


class Call:
    """One page WebSocket and at most one speech-to-text session.

    `mode` is "server" (this machine's microphone and speaker) or "talk" (the
    page's microphone and speaker, an in-person conversation).
    """

    def __init__(
        self,
        ws: web.WebSocketResponse,
        options: CallOptions,
        abort: Callable[[], None] = lambda: None,
    ) -> None:
        self.ws = ws
        self.mode = options.mode
        self.user_id, self.session_id = options.user_id, options.session_id
        self.owner = owner_key(options.user_id)
        self._summary_llm = options.summary_llm
        self._history = options.history
        self._abort = abort

        self.lines: deque[dict[str, Any]] = deque(maxlen=MAX_LINES)
        self.started_at = time.time()
        self.speaking = asyncio.Lock()
        self.mic: Any = None
        self.voice_mode = tts.MODE_DEFAULT
        self.telephony = options.phone_line
        self.last_lang: str | None = None
        self.ended = False
        self.carrier: Any = None  # the live phone call, when there is one
        self._was_phone_call = False
        self._seq = 0  # bumped by new_call, so a late summary cannot land
        self.closed_by_server = False  # set by `disconnect`, for the measurements
        self._stt_interrupted = False

        self._tasks: set[asyncio.Task[Any]] = set()
        self._replies: set[asyncio.Task[Any]] = set()
        self._reply_ids: deque[str] = deque(maxlen=REMEMBERED_REPLY_IDS)
        self._suggesting: asyncio.Task[Any] | None = None
        self._ending: asyncio.Task[Any] | None = None
        self._refining: asyncio.Task[Any] | None = None
        # Names each transcript for `translation` results; never reset, not even
        # by new_call, so a late result cannot attach to a newer line.
        self._line_ids = 0
        self.translation = LineTranslator(options.translation, self.send, self.spawn)

    # --- transport ---------------------------------------------------------

    async def send(self, payload: dict[str, Any]) -> None:
        if self.ws.closed:
            return
        try:
            await asyncio.wait_for(self.ws.send_json(payload), SEND_TIMEOUT_S)
        except TimeoutError:
            # The client stopped reading. Waiting longer would stall the call.
            await self.disconnect("slow_client")
            raise ConnectionResetError("client too slow") from None

    async def send_error(self, code: str, message: str) -> None:
        await self.send({"type": "error", "code": code, "message": message})

    async def disconnect(self, reason: str) -> None:
        self.closed_by_server = True
        metrics.ws_rejected.labels(reason).inc()
        log.info("ws.disconnecting", extra={"reason": reason})
        close = self.ws.close(code=CLOSE_CODES[reason], message=reason.encode())
        try:
            await asyncio.wait_for(close, CLOSE_TIMEOUT_S)
        except (TimeoutError, ConnectionError):
            self._abort()

    def spawn(self, work: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        """Run in the background, owned by this call: kept alive and cancelled with it."""
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._finished)
        return task

    def _finished(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        self._replies.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None and not isinstance(exc, ConnectionError):
            log.error("call.task_failed", exc_info=exc)  # a page leaving is not a fault

    # --- settings ----------------------------------------------------------

    async def set_voice(self, mode: str) -> None:
        """Switch this call's voice. Refuses the clone when none was loaded."""
        if mode == tts.MODE_CLONED and not tts.has_clone():
            await self.send_error("no_cloned_voice", "no cloned voice on this server")
            return
        self.voice_mode = mode
        await self.send({"type": "voice", "mode": mode})
        # The toggle in the page speaks the older shape; keep it in sync.
        await self.send({"type": "cloned_voice", "enabled": mode == tts.MODE_CLONED})

    async def set_translation(self, enabled: bool, target: str | None) -> None:
        """Translate this page's transcripts into `target`, or stop. Checked server-side."""
        await self.translation.configure(enabled, target)

    async def set_phone_line(self, enabled: bool) -> None:
        """Switch the microphone transform without touching the page's socket.

        The speech-to-text socket is rebuilt because its sample rate and voice
        detection settings are fixed per connection.
        """
        async with self.speaking:  # do not swap the microphone mid-utterance
            changed, self.telephony = enabled != self.telephony, enabled
            if changed and self.mic is not None and self.carrier is None:
                await self.stop_mic()
                await self.start_mic()
        await self.send({"type": "phone_line", "enabled": enabled})

    # --- listening ---------------------------------------------------------

    async def on_transcript(
        self, text: str, lang: str | None, latency_ms: int, audio_ms: int
    ) -> None:
        if self.ended:
            return
        if latency_ms:
            metrics.stt_seconds.observe(latency_ms / 1000)
            telemetry.record("stt_reported_latency", latency_ms)
        if audio_ms:
            telemetry.record("stt_segment", audio_ms)
        if looks_unusable(text, audio_ms):
            telemetry.record("call_events", a="unusable")
            await self.send({"type": "retry"})
            return
        telemetry.record("call_events", a="transcript")
        self._line_ids += 1
        line = {"who": "caller", "text": text, "lang": lang}
        self.lines.append(line)
        self.last_lang = lang or self.last_lang
        await self.send(
            {
                "type": "transcript",
                "id": self._line_ids,
                "text": text,
                "lang": lang,
                "latency_ms": latency_ms,
            }
        )
        self._offer_suggestions(text, lang)
        self.translation.offer(line, self._line_ids)

    async def on_stt_state(self, state: str) -> None:
        """The speech-to-text connection dropped, recovered or gave up."""
        if self.ended:
            return
        if state == "ready":
            if self._stt_interrupted:
                self._stt_interrupted = False
                await self.send({"type": "stt", "state": "ready"})
            return
        self._stt_interrupted = True
        own_mic_failed = state == "failed" and self.carrier is None
        if own_mic_failed:
            self.mic = None
        await self.send({"type": "stt", "state": state})
        if own_mic_failed and self.mode == MODE_TALK:
            await self.send({"type": "capture", "state": "error"})

    @property
    def reply_lang(self) -> str:
        """The language the reply is spoken in: the caller's, not the page's."""
        return tts.reply_language(self.last_lang)

    def _offer_suggestions(self, text: str, lang: str | None) -> None:
        """Ask for replies in the caller's language without delaying the transcript."""
        if not llm.available():
            return
        if self._suggesting:
            self._suggesting.cancel()  # the latest line wins
        self._suggesting = self.spawn(self._suggest(text, lang))

    async def _suggest(self, text: str, lang: str | None) -> None:
        # Starts right after the transcript was sent, so this measures M8.
        started = time.monotonic()
        context = [ln["text"] for ln in self.lines if ln["who"] == "caller"][-CONTEXT_LINES:]
        try:
            answer = await asyncio.wait_for(
                asyncio.to_thread(llm.direct_reply, text, lang, context), SUGGEST_TIMEOUT_S
            )
        except asyncio.CancelledError:
            telemetry.record("suggestions", a="cancelled")  # a newer line, or the end
            raise
        except Exception as exc:
            # The page keeps its built-in replies, so a failure changes nothing there.
            timed_out = isinstance(exc, TimeoutError)
            telemetry.record("suggestions", a="timeout" if timed_out else "failed")
            log.warning("llm.suggestion_failed", extra={"error": type(exc).__name__})
            return
        if suggested := chips.for_transcript(lang, answer):
            await self.send({"type": "suggest", "chips": suggested, "lang": lang})
            telemetry.record("suggestion_latency", elapsed_ms(started))
            telemetry.record("suggestions", a="ok")
        else:
            telemetry.record("suggestions", a="empty")

    async def on_audio(self, data: bytes) -> None:
        """Audio from the page: only in talk mode, and never into a phone call."""
        if self.ended or self.mode != MODE_TALK or self.carrier is not None:
            return
        if self.mic is not None:
            await self.mic.feed(data)

    async def start_capture(self) -> None:
        """The user pressed "Start listening", or "Try again" after a failure."""
        if self.ended or self.carrier is not None:
            return
        if self.mic is None:
            await self.start_mic()
        mic = self.mic
        ready = mic is not None and await mic.wait_ready(STT_READY_TIMEOUT_S)
        if self.ended or self.mic is not mic:
            return  # the call moved on, or the failure was already reported
        if not ready:
            await self.stop_mic()
        await self.send({"type": "capture", "state": "ready" if ready else "error"})

    async def start_mic(self) -> None:
        kind = BrowserMic if self.mode == MODE_TALK else MicSession
        self._stt_interrupted = False
        self.mic = kind(self.on_transcript, telephony=self.telephony, on_state=self.on_stt_state)
        await self.mic.start()

    async def stop_mic(self) -> None:
        mic, self.mic = self.mic, None
        if mic is not None:
            await mic.stop()

    # --- speaking ----------------------------------------------------------

    async def queue_reply(self, text: str, reply_id: str | None = None) -> None:
        text = text.strip()
        if not text or self.ended:
            return
        received = time.monotonic()
        if reply_id is not None:
            if reply_id in self._reply_ids:
                telemetry.record("call_events", a="reply_duplicate")
                return
            self._reply_ids.append(reply_id)
        if len(self._replies) >= MAX_PENDING_REPLIES:
            telemetry.record("call_events", a="reply_refused")
            await self.send_error("too_many_replies", "Wait for the current reply to finish.")
            return
        telemetry.record("call_events", a="reply")
        self._replies.add(self.spawn(self._reply(text, received)))

    @property
    def _output(self) -> str:
        """Where a reply is heard, for the measurements."""
        if self.carrier is not None:
            return "phone"
        return "page" if self.mode == MODE_TALK else "speaker"

    async def _reply(self, text: str, received: float) -> None:
        async with self.speaking:
            if self.ended:
                return
            started = time.monotonic()
            telemetry.record("reply_wait", (started - received) * 1000)
            output = self._output
            lang = self.reply_lang
            self.lines.append({"who": "me", "text": text, "lang": lang})
            await self.send({"type": "status", "state": "speaking"})
            if self.mic:
                self.mic.muted = True
            try:
                ttfa, cached = await self._speak(text, lang)
                if not cached:
                    metrics.tts_first_audio.observe(ttfa / 1000)
                    telemetry.record("tts_first_audio", ttfa)
                metrics.tts_requests.labels("cached" if cached else "ok").inc()
                telemetry.record("provider_requests", a="tts", b="cached" if cached else "ok")
                # M7: reply received → first audio, using the provider's own first-audio time.
                first_audio = (started - received) * 1000 + ttfa
                telemetry.record(
                    "reply_first_audio", first_audio, output, "cached" if cached else "uncached"
                )
                await self.send(
                    {"type": "speak", "text": text, "ttfa_ms": ttfa, "cached": cached, "lang": lang}
                )
            except ConnectionError:
                raise
            except Exception:
                metrics.tts_requests.labels("failed").inc()
                telemetry.record("provider_requests", a="tts", b="failed")
                log.exception("tts.reply_failed")
                await self.send_error("tts_failed", "The reply could not be spoken. Try again.")
            finally:
                if self.mic:
                    self.mic.muted = False
                if not self.ended:
                    await self.send({"type": "status", "state": "listening"})

    async def _speak(self, text: str, lang: str) -> tuple[int, bool]:
        if self.carrier is not None:
            return await self.carrier.speak(text, lang)
        if self.mode == MODE_TALK:
            return await self._speak_to_page(text, lang)
        return await tts.speak(text, mode=self.voice_mode, lang=lang)

    async def _speak_to_page(self, text: str, lang: str) -> tuple[int, bool]:
        """Stream the reply to the page instead of this machine's speaker.

        The page mutes its own capture until the audio has played. The server
        mutes for the time it takes to stream. Together they keep the page from
        transcribing itself.
        """

        async def emit(chunk: bytes) -> None:
            if self.ws.closed:
                raise ConnectionResetError("page gone")
            data = base64.b64encode(chunk).decode("ascii")
            await self.send({"type": "audio", "data": data, "rate": tts.RATE})

        ttfa, cached = await tts.stream_pcm(text, emit, mode=self.voice_mode, lang=lang)
        await self.send({"type": "audio", "data": "", "rate": tts.RATE, "final": True})
        return ttfa, cached

    # --- phone calls -------------------------------------------------------

    async def attach_carrier(self, carrier: Any) -> None:
        """A phone call arrived: its audio replaces this room's."""
        self.carrier = carrier
        self._was_phone_call = True
        await self.stop_mic()
        self.mic = carrier.mic
        if self.mode == MODE_TALK:
            await self.send({"type": "capture", "state": "stopped"})

    async def detach_carrier(self, carrier: Any) -> None:
        """The phone call ended. In talk mode the page must ask to listen again."""
        if self.carrier is not carrier:
            return
        self.carrier = None
        self.mic = None
        if self.mode == MODE_SERVER and not self.ended and not self.ws.closed:
            await self.start_mic()
        await self.send({"type": "carrier", "state": "ended"})

    # --- lifecycle ---------------------------------------------------------

    def end_call(self, lang: str | None = None) -> None:
        """Stop the call now; tear down and summarise in the background."""
        if not self.ended:
            self._ending = self.spawn(self._end(self._stop(), lang))

    def _stop(self) -> _Finished:
        """Mark the call over, synchronously, so nothing later can join it."""
        self.ended = True
        for task in self._replies:
            task.cancel()
        if self._suggesting:
            self._suggesting.cancel()
        self.translation.cancel()  # a result arriving now must not join the saved call
        channel = "phone" if self._was_phone_call else self.mode
        return _Finished(self._seq, self.started_at, list(self.lines), channel)

    async def _release_audio(self, reason: str) -> None:
        if self.carrier is not None:
            await self.carrier.hangup(reason)
        await self.stop_mic()

    async def _end(self, finished: _Finished, lang: str | None) -> None:
        """Send the extractive summary, which is complete by itself.

        The model may then improve its wording, in the page's language because
        the summary is for the user, not the caller.
        """
        if self.mode == MODE_TALK:
            await self.send({"type": "capture", "state": "stopped"})
        await self._release_audio("user_ended")
        base = cards.build_summary(finished.lines, finished.started_at, time.time())
        await self.send({"type": "summary", **base})
        saved_as = await self._save(finished, base)
        if finished.lines and self._summary_llm and llm.available():
            self._refining = self.spawn(self._refine(finished, base, saved_as, lang))

    async def _refine(
        self,
        finished: _Finished,
        base: dict[str, Any],
        saved_as: uuid.UUID | None,
        lang: str | None,
    ) -> None:
        try:
            better = await asyncio.wait_for(
                asyncio.to_thread(llm.summary, finished.lines, lang or "en"), SUMMARY_LLM_TIMEOUT_S
            )
        except Exception as exc:
            log.warning("llm.summary_failed", extra={"error": type(exc).__name__})
            return
        merged = cards.merge_summary(base, better)
        if merged == base:
            return
        if finished.seq == self._seq:  # otherwise a new call is already on screen
            await self.send({"type": "summary", **merged})
        await self._save_better(saved_as, merged)

    async def _save(self, finished: _Finished, summary: dict[str, Any]) -> uuid.UUID | None:
        try:
            if self._history is None or self.user_id is None:
                cards.write_summary(summary, cards.CACHE)
                return None
            if not finished.lines:
                return None
            call = FinishedCall(
                channel=finished.channel,
                started_at=datetime.fromtimestamp(finished.started_at, UTC),
                ended_at=datetime.now(UTC),
                lines=finished.lines,
                summary=summary,
            )
            metrics.history_saves_active.inc()
            try:
                return await self._history.save(self.user_id, call)
            finally:
                metrics.history_saves_active.dec()
        except Exception:
            log.exception("history.save_failed")  # the summary already reached the page
            return None

    async def _save_better(self, saved_as: uuid.UUID | None, summary: dict[str, Any]) -> None:
        try:
            if self._history is None or self.user_id is None:
                cards.write_summary(summary, cards.CACHE)
            elif saved_as is not None:
                await self._history.update_summary(self.user_id, saved_as, summary)
        except Exception:
            log.exception("history.update_failed")

    async def _abandon(self, reason: str) -> None:
        """End without a summary on screen: the page left, or moved on."""
        if self._ending:
            await asyncio.wait([self._ending])
        if self.ended:
            return
        finished = self._stop()
        await self._release_audio(reason)
        if self.user_id is not None:
            await self._save(
                finished, cards.build_summary(finished.lines, finished.started_at, time.time())
            )

    async def new_call(self) -> None:
        """Forget this conversation and start another on the same page."""
        await self._abandon("user_ended")
        await self.stop_mic()
        self._seq += 1
        self.translation.forget()
        self.lines.clear()
        self.started_at = time.time()
        self.last_lang = None
        self._was_phone_call = False
        self._ending = None
        self.ended = False
        if self.mode == MODE_SERVER:
            await self.start_mic()
        else:
            # Microphone access needs a fresh tap, so the page must ask again.
            await self.send({"type": "capture", "state": "stopped"})

    async def close(self) -> None:
        """The page is gone: leave nothing listening, speaking or connected."""
        frames = getattr(self.mic, "frames_in", 0), getattr(self.mic, "gaps", 0)
        await self._abandon("page_closed")
        await self.stop_mic()
        # A finished call's better summary is still worth saving.
        pending = [task for task in self._tasks if task is not self._refining]
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if self._refining:
            await asyncio.wait([self._refining])  # bounded by its own timeout
        if frames[0]:
            log.info("call.audio", extra={"frames_in": frames[0], "gaps": frames[1]})
