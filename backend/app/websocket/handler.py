"""The `/ws` endpoint: admission, limits and message dispatch."""

import asyncio
import logging
import uuid

from aiohttp import WSMsgType, web

import tts
from app.api.security import bearer_token, check_origin
from app.context import CONTEXT, Context
from app.core import metrics, telemetry
from app.core.errors import Unauthorized
from app.core.logging import connection_id
from app.core.ratelimit import TokenBucket
from app.db.models import Role
from app.services.auth import Principal
from app.websocket import call as calls
from app.websocket import protocol
from app.websocket.call import MODE_SERVER, MODE_TALK, Call, CallOptions

log = logging.getLogger(__name__)

HEARTBEAT_S = 30
MAX_MESSAGE_BYTES = 64 * 1024
MAX_AUDIO_BYTES = 8 * 1024  # the page sends 1024 at a time
MAX_VIOLATIONS = 20


def close_outcome(code: int | None, by_server: bool) -> str:
    """How a page connection ended: by this server, normally, or cut off.

    `code` alone cannot tell: after the server closes, it holds the page's reply.
    """
    if by_server:
        return "server"
    if code in (1000, 1001):
        return "normal"
    return "abnormal"  # 1006 or no close frame at all


async def _authenticate(request: web.Request, context: Context) -> Principal | None:
    """The user behind this connection, or None when sign-in is turned off."""
    if context.accounts is None:
        return None
    auth = context.accounts.auth
    if token := bearer_token(request):  # command-line clients
        return await auth.authenticate(auth.decode(token))
    for offered in request.headers.get("Sec-WebSocket-Protocol", "").split(","):
        if offered.strip().startswith(protocol.TICKET_PREFIX):
            ticket = offered.strip().removeprefix(protocol.TICKET_PREFIX)
            return await auth.authenticate(context.tickets.redeem(ticket))
    raise Unauthorized("Sign in to continue.")


def _choose_mode(request: web.Request, principal: Principal | None) -> str:
    """The server's microphone hears a whole room, so only trusted roles may use it."""
    if request.query.get("mode") == MODE_TALK:
        return MODE_TALK
    if principal is None:
        return MODE_SERVER
    trusted = Role(principal.user.role).includes(Role.OPERATOR)
    available = trusted and calls.server_microphone_available(lambda *_: None)
    return MODE_SERVER if available else MODE_TALK


async def ws_handler(request: web.Request) -> web.StreamResponse:
    context = request.app[CONTEXT]
    check_origin(request)
    principal = await _authenticate(request, context)
    mode = _choose_mode(request, principal)

    ws = web.WebSocketResponse(
        heartbeat=HEARTBEAT_S,
        max_msg_size=MAX_MESSAGE_BYTES,
        protocols=(protocol.SUBPROTOCOL,),
        timeout=calls.CLOSE_TIMEOUT_S,
    )
    await ws.prepare(request)
    connection_id.set(uuid.uuid4().hex[:12])

    options = CallOptions(
        mode=mode,
        phone_line=context.settings.phone_line,
        summary_llm=context.settings.summary_llm,
        user_id=principal.user.id if principal else None,
        session_id=principal.session_id if principal else None,
        history=context.accounts.history if context.accounts else None,
        translation=context.translation,
    )
    transport = request.transport
    call = Call(ws, options, abort=transport.abort if transport else lambda: None)
    log.info("ws.connected", extra={"mode": mode, "user_id": str(call.user_id or "")})
    replaced = context.pages.add(call)
    try:
        if replaced is not None:
            await replaced.disconnect("replaced")
        await _greet(call)
        call.spawn(_expire(call, context.settings.ws_max_session_s))
        await _receive(call)
    except ConnectionError:
        log.debug("ws.client_left")  # mid-message; cleanup below is all that remains
    finally:
        context.pages.remove(call)
        # Before the cleanup, which continues by itself: when the page has left,
        # aiohttp cancels this handler at that await and nothing after it runs.
        outcome = close_outcome(ws.close_code, call.closed_by_server)
        telemetry.record("ws_closes", a=outcome)
        log.info("ws.disconnected", extra={"code": ws.close_code, "outcome": outcome})
        await context.cleanup.run(call.close())
    return ws


async def _greet(call: Call) -> None:
    # In talk mode the page owns the device, so this machine's is not relevant.
    mic = call.mode == MODE_TALK or calls.server_microphone_available(call.on_transcript)
    await call.send(
        {
            "type": "hello",
            "models": {"stt": "prisma-v3.0", "tts": "timbre-v3.0"},
            "mic": mic,
            "mode": call.mode,
            "voice": call.voice_mode,
            "cloned_voice": False,
            "cloned_voice_available": tts.has_clone(),
            "phone_line": call.telephony,
            # Optional: a page that does not know this field ignores it.
            "translation": call.translation.hello(),
        }
    )
    # Talk mode waits for a tap, which browsers require for microphone access.
    if call.mode == MODE_SERVER and mic:
        await call.start_mic()


async def _expire(call: Call, after_s: float) -> None:
    """Bound how long a forgotten tab can stream audio to a paid provider."""
    await asyncio.sleep(after_s)
    while call.carrier is not None:  # noqa: ASYNC110  (a phone call in progress finishes)
        await asyncio.sleep(5)
    await call.disconnect("expired")


async def _receive(call: Call) -> None:
    # Audio arrives at 31 frames a second; the burst covers a stalled network.
    audio = TokenBucket(rate=64, capacity=256)
    control = TokenBucket(rate=10, capacity=40)
    violations = 0
    async for message in call.ws:
        if message.type is WSMsgType.BINARY:
            if len(message.data) > MAX_AUDIO_BYTES:
                violations += 1
            elif audio.take():
                await call.on_audio(message.data)
        elif message.type is WSMsgType.TEXT:
            if not control.take():
                await call.disconnect("policy")
                return
            try:
                parsed = protocol.parse(message.data)
                telemetry.record("ws_messages", a=getattr(parsed, "type", "unknown"))
                if parsed is not None:
                    await _dispatch(call, parsed)
            except protocol.MalformedMessage:
                telemetry.record("ws_messages", a="malformed")
                violations += 1
            except protocol.InvalidMessage as exc:
                telemetry.record("ws_messages", a="invalid")
                violations += 1
                await call.send_error("invalid_message", f"Invalid '{exc}' message.")
        if violations >= MAX_VIOLATIONS:
            metrics.ws_rejected.labels("violations").inc()
            await call.disconnect("policy")
            return


async def _dispatch(call: Call, message: protocol.ClientMessage) -> None:
    """Start slow work without waiting for it, so audio keeps flowing meanwhile."""
    match message:
        case protocol.Reply(text=text, id=reply_id):
            await call.queue_reply(text, reply_id)
        case protocol.EndCall(lang=lang):
            call.end_call(lang)
        case protocol.NewCall():
            await call.new_call()
        case protocol.StartCapture():
            call.spawn(call.start_capture())
        case protocol.SetVoice(mode=mode):
            await call.set_voice(mode)
        case protocol.SetPhoneLine(enabled=enabled):
            call.spawn(call.set_phone_line(enabled))
        case protocol.SetClonedVoice(enabled=enabled):
            await call.set_voice("cloned" if enabled else "default")
        case protocol.SetTranslation(enabled=enabled, target=target):
            await call.set_translation(enabled, target)
