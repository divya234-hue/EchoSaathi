"""A real phone call: Exotel AgentStream in, Prisma/Timbre in the middle.

This is the **pilot** leg, behind `EXOTEL_WS_TOKEN`. Without that variable the
route answers 503 and nothing changes, which is why the demo path and the
60-second video are unaffected (D-014 amendment, `docs/EXOTEL-BRIDGE.md`).

Exotel's Voicebot applet opens one websocket per inbound call:

    wss://<public-host>/exotel/ws?token=<EXOTEL_WS_TOKEN>&sample-rate=8000
    wss://<public-host>/exotel/ws/<EXOTEL_WS_TOKEN>          (or in the path)

Events from Exotel: `connected`, `start`, `media`, `mark`, `dtmf`, `stop`.
Audio both ways: base64 raw PCM, 16-bit signed little-endian, mono, 8 kHz.

The call is shown on one page: the newest one of the user who owns the dialled
number (`phone_routes`), or the only user's when sign-in is off. A number nobody
owns, or an owner without a free page, ends the call instead of guessing.

What is verified: the protocol below was tested against a **real Indian trial
call on 14 Nov** by the spike this module comes from (see EXOTEL-SPIKE.md), the
framing/parsing is covered by tests with a simulated Exotel client, and this
module itself ran a live call on 15 Nov: the masked caller reached the page, the
`start` event carried a call SID, the reply was heard without gaps, and the
hangup answered `200` with the handset dropping. What is **not** verified on a
real line: multi-user routing (tested with simulated carriers only), and the two
WAN latency legs.
"""
from __future__ import annotations

import asyncio
import base64
import hmac
import json
import logging
import os
import re
import time
import uuid
from datetime import UTC, datetime

import requests
from aiohttp import WSMsgType, web

import chips
import tts
from app.api.security import bearer_token
from app.context import CONTEXT, Context
from app.core import metrics, telemetry
from app.core.config import ExotelConfig
from app.core.logging import connection_id
from app.core.resilience import backoff
from app.db.models import PhoneCall
from app.websocket.registry import LOCAL_OWNER, owner_key
from stt import BrowserMic, FrameParser

log = logging.getLogger("app.exotel")

RATE = 8000                      # Exotel's sample rate for a voice call
FRAME = 1024                     # what Prisma takes at 8 kHz: 64 ms
OUT_CHUNK = 3200                 # 200 ms outbound, the shape the trial used
OUT_PERIOD = OUT_CHUNK / (RATE * 2)   # 0.2 s: the play time of one chunk
PREFILL = 6400                   # 400 ms of audio before the first frame
WS_TOKEN = "EXOTEL_WS_TOKEN"     # noqa: S105  (the variable, not the value)

START_TIMEOUT_S = 10.0           # a socket that never starts a call
IDLE_TIMEOUT_S = 30.0            # Exotel sends media continuously, even silence
MAX_CALL_S = 2 * 3600.0
MAX_MESSAGE_BYTES = 256 * 1024
HANGUP_ATTEMPTS = 2

# Identifiers are put into a URL that carries our credentials.
_SID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def enabled() -> bool:
    """The bridge is opt-in: no token in the environment, no route."""
    return bool(os.environ.get(WS_TOKEN))


def token_ok(value: str | None) -> bool:
    expected = os.environ.get(WS_TOKEN, "")
    return bool(expected) and hmac.compare_digest(value or "", expected)


def mask_number(value: str | None) -> str:
    """Last four digits only: a real number never reaches the page or a log."""
    digits = "".join(ch for ch in (value or "") if ch.isdigit())
    return f"••••{digits[-4:]}" if len(digits) >= 4 else "••••"


def media_pcm(payload: str | None) -> bytes | None:
    """One Exotel media payload -> PCM bytes, or None if it is not base64."""
    if not payload:
        return None
    try:
        pcm = base64.b64decode(payload, validate=True)
    except (ValueError, TypeError):
        return None
    return pcm or None


def out_chunks(pcm: bytes, size: int = OUT_CHUNK) -> list[bytes]:
    """Pad the tail to one Exotel chunk: the trial's sender expected 3200 B."""
    chunks = [pcm[i:i + size] for i in range(0, len(pcm), size)]
    if chunks and len(chunks[-1]) < size:
        chunks[-1] += b"\x00" * (size - len(chunks[-1]))
    return chunks


def _first(*values) -> str:
    """The first usable string; a carrier field of another type is ignored."""
    return next((v for v in values if isinstance(v, str) and v), "")


def start_fields(event: dict) -> dict:
    start = event.get("start")
    if not isinstance(start, dict):
        start = {}

    def sid(*values) -> str:
        value = _first(*values)
        return value if _SID.fullmatch(value) else ""

    return {
        "sid": sid(event.get("stream_sid"), event.get("streamSid"),
                   start.get("stream_sid"), start.get("streamSid")),
        # The REST API addresses the call by its call SID. Ending the line with
        # the stream SID is a hard 403, so the two ids are kept apart.
        "call_sid": sid(start.get("call_sid"), start.get("callSid"),
                        event.get("call_sid")),
        "account_sid": sid(start.get("account_sid"), start.get("accountSid"),
                           event.get("account_sid")),
        "from": _first(start.get("from")),
        "to": _first(start.get("to")),
    }


def api_host(subdomain: str) -> str:
    """`api` and `api.exotel.com` both mean the same host.

    The console shows the subdomain; pasting the whole hostname is the obvious
    mistake, and the doubled-domain URL is a 404 that looks like a bad key.
    """
    value = (subdomain or "").strip().rstrip("/")
    return value if "." in value else f"{value}.exotel.com"


def hangup_request(call_sid: str, account_sid: str = "") -> tuple[str, dict] | None:
    """Exotel's hangup: POST the call resource's `/Hangup`, or None when unset.

    Measured against the live API on 15 Nov: `POST .../Calls/{call_sid}` answers
    `403 Method not allowed` and `PUT` answers `405 Method not available`, while
    `POST .../Calls/{call_sid}/Hangup` answers `200 Hangup Successful`. The id is
    the **call SID** from the stream's `start` event; the stream SID is a
    different id and cannot end the line.
    """
    config = ExotelConfig.from_env()
    # Our own account wins: the credentials belong to it.
    account = config.account_sid or account_sid
    if not (call_sid and account and config.subdomain):
        return None
    path = config.hangup_path.format(account=account, sid=call_sid)
    return f"https://{api_host(config.subdomain)}{path}", {"Status": "completed"}


def _post_hangup(url: str, form: dict) -> int:
    """Blocking. -> the HTTP status, after one retry for a transient failure."""
    config = ExotelConfig.from_env()
    for attempt in range(HANGUP_ATTEMPTS):
        last = attempt == HANGUP_ATTEMPTS - 1
        try:
            status = requests.post(
                url, data=form, auth=(config.api_key, config.api_token),
                timeout=5, allow_redirects=False).status_code
        except requests.RequestException:
            if last:
                raise
        else:
            if status < 500 or last:
                return status
        time.sleep(backoff(attempt))
    raise AssertionError("unreachable")


class CarrierCall:
    """One inbound call: carrier media -> Prisma, the page's replies -> carrier."""

    def __init__(self, ws: web.WebSocketResponse, context: Context):
        self.ws = ws
        self.context = context
        self.page = None           # the page this call is shown on
        self.user_id: uuid.UUID | None = None
        self.caller = ""           # masked
        self.sid = ""              # the stream SID: what outbound media carries
        self.call_sid = ""         # the call SID: what the REST hangup needs
        self.account_sid = ""
        self.started_at = datetime.now(UTC)
        self.end_reason = ""
        self.mic: BrowserMic | None = None
        self.parser = FrameParser()
        self.in_bytes = 0
        self.out_bytes = 0
        self.closed = False
        self._out: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._drained = asyncio.Event()
        self._drained.set()
        self._tasks: set[asyncio.Task] = set()
        self._speaking = asyncio.Lock()

    def _spawn(self, work) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # --- Exotel -> us ----------------------------------------------------

    async def run(self):
        self._spawn(self._pacer())
        reason = "server_stopped"
        try:
            async with asyncio.timeout(MAX_CALL_S):
                reason = await self._receive()
        except TimeoutError:
            reason = "max_duration"
        except ConnectionError:
            reason = "connection_lost"
        finally:
            if reason in ("caller_hangup", "connection_lost"):
                await self.context.cleanup.run(self.close(reason))
            else:
                await self.context.cleanup.run(self._end(reason))

    async def _receive(self) -> str:
        """Handle events until the call is over. -> why it ended."""
        start_by = time.monotonic() + START_TIMEOUT_S
        while True:
            wait_s = (IDLE_TIMEOUT_S if self.page is not None
                      else start_by - time.monotonic())
            try:
                async with asyncio.timeout(max(0.0, wait_s)):
                    msg = await self.ws.receive()
            except TimeoutError:
                return "idle_timeout" if self.page is not None else "start_timeout"
            if msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED,
                            WSMsgType.ERROR):
                return "connection_lost"
            if msg.type is not WSMsgType.TEXT:
                continue
            try:
                event = json.loads(msg.data)
            except (ValueError, RecursionError):
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("event")
            if kind == "start" and self.page is None:
                if problem := await self.on_start(event):
                    return problem
            elif kind == "media":
                await self.on_media(event)
            elif kind == "stop":
                return "caller_hangup"

    async def on_start(self, event: dict) -> str | None:
        """Connect the call to its owner's page. -> why that is impossible."""
        fields = start_fields(event)
        self.sid = fields["sid"]
        self.call_sid = fields["call_sid"]
        self.account_sid = fields["account_sid"]
        self.caller = mask_number(fields["from"])
        if not self.sid:
            return "invalid_start"
        owner = LOCAL_OWNER
        accounts = self.context.accounts
        if accounts is not None:
            self.user_id = await accounts.admin.phone_owner(fields["to"])
            if self.user_id is None:
                return "no_route"
            owner = owner_key(self.user_id)
        target = self.context.pages.available_for_phone(owner)
        if target is None:
            return "no_page"
        self.page = target
        self.mic = BrowserMic(self._on_transcript, rate=RATE, telephony=True,
                              on_state=self._on_stt_state)
        await target.attach_carrier(self)
        await self.mic.start()
        await target.send({"type": "carrier", "state": "live",
                           "from": self.caller})
        # Whether the start event carried a caller and a call SID at all. Not the
        # digits, even masked: logs may be kept when the user keeps no history.
        log.info("carrier.live", extra={"has_caller": self.caller != mask_number(""),
                                        "has_call_sid": bool(self.call_sid)})
        return None

    async def on_media(self, event: dict):
        media = event.get("media")
        pcm = media_pcm(media.get("payload")) if isinstance(media, dict) else None
        if not pcm or self.mic is None:
            return
        self.in_bytes += len(pcm)
        for frame in self.parser.feed(pcm):
            await self.mic.feed(frame)

    async def _on_transcript(self, text, lang, latency_ms, audio_ms):
        # The caller's language is known from the first transcript, which is a
        # few seconds before the user can type a reply: enough time to buy the
        # acknowledgement, so the first reply already has an instant first word.
        if lang:
            phrase = chips.ack(lang)
            if not tts.is_cached(phrase, lang):
                self._spawn(self._warm_ack(phrase, lang))
        if self.page is not None:
            await self.page.on_transcript(text, lang, latency_ms, audio_ms)

    async def _on_stt_state(self, state: str):
        if self.page is not None:
            await self.page.on_stt_state(state)

    # --- us -> Exotel ----------------------------------------------------

    async def _send_media(self, payload_b64: str) -> bool:
        if not self.sid or self.ws.closed:
            return False
        try:
            await self.ws.send_json({"event": "media", "stream_sid": self.sid,
                                     "media": {"payload": payload_b64}})
            return True
        except ConnectionError:
            return False

    async def _pacer(self):
        """One 3200-byte chunk every 200 ms, on a deadline, as the trial did.

        Sleeping a fixed 200 ms *after* each send makes the real cadence
        send-time + 200 ms, which slowly underruns the carrier's buffer and
        makes the reply break up. The schedule is absolute instead: chunk *n*
        goes at t0 + n*200 ms. A gap longer than one chunk (the latency before
        the first audio) resyncs rather than bursting to catch up.
        """
        loop = asyncio.get_running_loop()
        next_at: float | None = None
        while not self.closed:
            chunk = await self._out.get()
            if chunk is None:
                return
            self._drained.clear()
            now = loop.time()
            if next_at is None or now - next_at > OUT_PERIOD:
                next_at = now
            await asyncio.sleep(max(0.0, next_at - now))
            try:
                await self._send_media(base64.b64encode(chunk).decode("ascii"))
                self.out_bytes += len(chunk)
            finally:
                if self._out.empty():
                    self._drained.set()
            next_at += OUT_PERIOD

    def _queue_ack(self, lang: str) -> int:
        """Queue the cached acknowledgement; return the bytes queued (0 if none).

        Reads straight from the clip cache — a synthesis here would defeat the
        point. When the clip is missing this fires a background synthesis so the
        *next* reply has one, and this reply goes out unchanged.
        """
        phrase = chips.ack(lang)
        try:
            with open(tts.cached_path(phrase, lang), "rb") as f:
                pcm = f.read()
        except OSError:
            self._spawn(self._warm_ack(phrase, lang))
            return 0
        queued_bytes = 0
        for piece in out_chunks(pcm, OUT_CHUNK):
            self._out.put_nowait(piece)
            queued_bytes += len(piece)
        return queued_bytes

    async def _warm_ack(self, phrase: str, lang: str):
        try:
            await tts.warm(phrase, lang, rate=RATE)
        except Exception as exc:          # an extra, never fatal
            log.warning("carrier.ack_failed", extra={"error": type(exc).__name__})

    async def speak(self, text: str, lang: str):
        """Speak the page's reply down the line. -> (ttfa_ms, cached).

        The carrier microphone is muted from the first audio until the last of
        it has played, so the caller's phone echoing Timbre back is never
        transcribed (D-005, carrier version). It is not muted during synthesis:
        a reply can take seconds to start, and the caller should not go deaf
        while the model thinks.
        """
        async with self._speaking:
            # Clear before enqueuing: an `emit` can fill the whole queue without
            # yielding, so a pre-set event would claim the audio had played.
            self._drained.clear()
            buf = bytearray()
            started = False
            queued = 0

            async def emit(chunk: bytes):
                nonlocal started, queued
                if self.closed:
                    raise ConnectionResetError("the phone call ended")
                if not started:
                    started = True
                    # Mute when audio is actually queued, not before: Timbre can
                    # take seconds, and muting through the whole generation cuts
                    # off whatever the caller says while it thinks.
                    if self.mic:
                        self.mic.muted = True
                # Carry the remainder across streamed chunks. Padding each one
                # to 3200 bytes with `out_chunks` would insert a silence gap
                # whenever the model's chunk size is not a multiple of it, and
                # that is what made the reply stutter on the handset.
                buf.extend(chunk)
                while len(buf) >= OUT_CHUNK:
                    self._out.put_nowait(bytes(buf[:OUT_CHUNK]))
                    del buf[:OUT_CHUNK]
                    queued += OUT_CHUNK

            # A one-word acknowledgement goes out first when it is already
            # cached and the reply itself is not: the pacer plays it while the
            # reply is still being synthesised, so the caller hears something in
            # ~0.3 s instead of 1.5-7 s of silence.
            acked = 0
            if not tts.is_cached(text, lang):
                acked = self._queue_ack(lang)
                queued += acked

            try:
                ttfa, cached = await tts.stream_pcm(text, emit, rate=RATE,
                                                    lang=lang)
                if buf:                  # the only pad: at the true end
                    tail = bytes(buf) + b"\x00" * (OUT_CHUNK - len(buf))
                    self._out.put_nowait(tail)
                    queued += OUT_CHUNK
                if self.closed:
                    raise ConnectionResetError("the phone call ended")
                if not self._out.empty():
                    self._drained.clear()    # a stale "drained" must not shortcut
                # Let the pacer finish what is queued before unmuting.
                try:
                    await asyncio.wait_for(self._drained.wait(),
                                           timeout=queued / (RATE * 2) + 5)
                except TimeoutError:
                    log.warning("carrier.playback_late")
            finally:
                if self.mic:
                    self.mic.muted = False
            log.info("carrier.reply", extra={
                "ttfa_ms": ttfa, "cached": cached, "ack": bool(acked),
                "audio_s": round(queued / (RATE * 2), 1)})
            return ttfa, cached

    async def _end(self, reason: str) -> None:
        await self.hangup(reason)

    async def hangup(self, reason: str = "user_ended") -> bool:
        """End the call: Exotel REST hangup, then close the socket.

        Returns whether the carrier acknowledged. A refusal is logged rather
        than swallowed: "End call did nothing" was a silent 403 (wrong method,
        wrong id) for a whole evening, and the log is the only way to see it on
        a handset. The key never appears — only the status.
        """
        if self.closed:
            return False
        self.end_reason = self.end_reason or reason
        request = hangup_request(self.call_sid, self.account_sid)
        acknowledged = False
        if request is None:
            log.warning("carrier.hangup_not_configured")
            telemetry.record("exotel_hangups", a="skipped")
        else:
            try:
                status = await asyncio.to_thread(_post_hangup, *request)
                acknowledged = 200 <= status < 300
                log.info("carrier.hangup", extra={"status": status})
            except requests.RequestException as exc:
                log.warning("carrier.hangup_failed",
                            extra={"error": type(exc).__name__})
            outcome = "ok" if acknowledged else "failed"
            telemetry.record("exotel_hangups", a=outcome)
            telemetry.record("provider_requests", a="exotel", b=outcome)
        await self.close(reason)
        return acknowledged

    async def close(self, reason: str):
        if self.closed:
            return
        self.closed = True
        self.end_reason = self.end_reason or reason
        self._drained.set()        # unblock a `speak` waiting on the pacer
        for task in list(self._tasks):
            task.cancel()
        if self.mic is not None:
            await self.mic.stop()
            self.mic = None
        try:
            if self.page is not None:
                await self.page.detach_carrier(self)
            await asyncio.wait_for(self.ws.close(), timeout=3)
        except (ConnectionError, TimeoutError):
            pass
        metrics.phone_calls.labels(self.end_reason).inc()
        log.info("carrier.ended", extra={"reason": self.end_reason})
        await self._record()

    async def _record(self):
        """Offer who, when and why to the owner's history, which may decline it."""
        accounts = self.context.accounts
        if accounts is None or self.user_id is None:
            return
        try:
            await accounts.history.record_phone_call(PhoneCall(
                user_id=self.user_id,
                provider_call_id=self.call_sid,
                caller_masked=self.caller,
                started_at=self.started_at,
                ended_at=datetime.now(UTC),
                end_reason=self.end_reason,
            ))
        except Exception:
            log.exception("carrier.record_failed")


def request_token(request) -> str | None:
    """The bridge secret, from a header, the query string or the path.

    Exotel's Voicebot applet stores one URL and some consoles drop its query
    string when the applet is saved. The call then arrives as a bare
    `/exotel/ws` and the gate refuses it, which looks exactly like a dead
    bridge from the handset. The path form (`/exotel/ws/<token>`) survives that,
    so all are accepted; the comparison is the same one either way.
    """
    return (bearer_token(request) or request.query.get("token")
            or request.match_info.get("token"))


def _reject(status: int, reason: str, text: str) -> web.Response:
    metrics.ws_rejected.labels(reason).inc()
    return web.Response(status=status, text=text)


async def ws_handler(request: web.Request):
    """`/exotel/ws` — Exotel only, and only when the token is configured."""
    if not enabled():
        return _reject(503, "carrier_disabled",
                       "carrier bridge disabled: set EXOTEL_WS_TOKEN")
    if not token_ok(request_token(request)):
        return _reject(403, "carrier_token", "bad carrier token")
    context = request.app[CONTEXT]
    pages = context.pages
    # Who is being called is only known from the `start` event. Without accounts
    # there is one user, so a useless call can be refused before it is answered.
    nobody = (pages.available_for_phone(LOCAL_OWNER) is None
              if context.accounts is None else not pages.has_pages())
    if nobody or not pages.reserve_phone_call():
        return _reject(409, "carrier_busy",
                       "no live page for the call, or a call is live")
    metrics.ws_connections.labels("carrier").inc()
    try:
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=MAX_MESSAGE_BYTES)
        await ws.prepare(request)
        connection_id.set(uuid.uuid4().hex[:12])
        await CarrierCall(ws, context).run()
        return ws
    finally:
        metrics.ws_connections.labels("carrier").dec()
        pages.release_phone_call()
