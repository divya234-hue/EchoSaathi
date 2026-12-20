"""The signed-in user's own settings, history and WebSocket tickets."""

from aiohttp import web

from app.api.schemas import (
    ConversationDetailOut,
    ConversationOut,
    ConversationQuery,
    DeleteAccountBody,
    PhoneCallOut,
    PreferencesBody,
    UserOut,
    read_body,
    read_id,
    read_page,
    read_query,
    respond,
    respond_page,
)
from app.api.security import require_user
from app.context import CONTEXT
from app.core.security import AccessClaims
from app.services.history import ConversationFilter

routes = web.RouteTableDef()


@routes.patch("/api/me")
async def update_preferences(request: web.Request) -> web.Response:
    principal = await require_user(request)
    body = await read_body(request, PreferencesBody)
    auth = request.app[CONTEXT].require_accounts().auth
    user = await auth.set_save_history(principal.user.id, body.save_history)
    return respond(UserOut.model_validate(user))


@routes.delete("/api/me")
async def delete_account(request: web.Request) -> web.Response:
    context = request.app[CONTEXT]
    principal = await require_user(request)
    context.limiter.check(f"delete:{principal.user.id}", limit=5, window_s=300)
    body = await read_body(request, DeleteAccountBody)
    await context.require_accounts().auth.delete_account(principal.user, body.password)
    await context.pages.disconnect(user_id=principal.user.id)
    return web.Response(status=204)


@routes.post("/api/ws-ticket")
async def ws_ticket(request: web.Request) -> web.Response:
    context = request.app[CONTEXT]
    principal = await require_user(request)
    context.limiter.check(f"ticket:{principal.user.id}", limit=30, window_s=60)
    ticket = context.tickets.issue(AccessClaims(principal.user.id, principal.session_id))
    return web.json_response({"ticket": ticket})


@routes.get("/api/conversations")
async def conversations(request: web.Request) -> web.Response:
    principal, query = await require_user(request), read_query(request, ConversationQuery)
    history = request.app[CONTEXT].require_accounts().history
    wanted = ConversationFilter(query.q.strip(), query.since, query.until)
    page = await history.conversations(principal.user.id, query.limit, query.offset, wanted)
    return respond_page(ConversationOut, page, query)


@routes.get("/api/conversations/{id}")
async def conversation(request: web.Request) -> web.Response:
    principal = await require_user(request)
    history = request.app[CONTEXT].require_accounts().history
    row = await history.conversation(principal.user.id, read_id(request))
    return respond(ConversationDetailOut.model_validate(row))


@routes.delete("/api/conversations/{id}")
async def delete_conversation(request: web.Request) -> web.Response:
    principal = await require_user(request)
    history = request.app[CONTEXT].require_accounts().history
    await history.delete_conversation(principal.user.id, read_id(request))
    return web.Response(status=204)


@routes.get("/api/phone-calls")
async def phone_calls(request: web.Request) -> web.Response:
    principal, query = await require_user(request), read_page(request)
    history = request.app[CONTEXT].require_accounts().history
    page = await history.phone_calls(principal.user.id, query.limit, query.offset)
    return respond_page(PhoneCallOut, page, query)
