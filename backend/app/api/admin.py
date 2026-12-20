"""Administrator endpoints: users and phone routes."""

import logging

from aiohttp import web

from app.api.schemas import (
    AdminUserOut,
    PhoneRouteBody,
    PhoneRouteOut,
    UpdateUserBody,
    read_body,
    read_id,
    read_page,
    respond,
    respond_page,
)
from app.api.security import require_user
from app.context import CONTEXT
from app.db.models import Role

log = logging.getLogger(__name__)
routes = web.RouteTableDef()


@routes.get("/api/admin/users")
async def users(request: web.Request) -> web.Response:
    await require_user(request, Role.ADMIN)
    query = read_page(request)
    page = await request.app[CONTEXT].require_accounts().admin.users(query.limit, query.offset)
    return respond_page(AdminUserOut, page, query)


@routes.patch("/api/admin/users/{id}")
async def update_user(request: web.Request) -> web.Response:
    context = request.app[CONTEXT]
    accounts = context.require_accounts()
    actor = (await require_user(request, Role.ADMIN)).user
    body = await read_body(request, UpdateUserBody)
    user = await accounts.admin.update_user(actor, read_id(request), body.role, body.is_active)
    if body.is_active is False:
        await accounts.auth.revoke_user(user.id)
    # Live pages were opened with the old permissions.
    await context.pages.disconnect(user_id=user.id)
    log.info(
        "admin.user_updated",
        extra={"actor_id": str(actor.id), "user_id": str(user.id), "role": user.role},
    )
    return respond(AdminUserOut.model_validate(user))


@routes.get("/api/admin/phone-routes")
async def phone_routes(request: web.Request) -> web.Response:
    await require_user(request, Role.ADMIN)
    rows = await request.app[CONTEXT].require_accounts().admin.phone_routes()
    items = [PhoneRouteOut.model_validate(row).model_dump(mode="json") for row in rows]
    return web.json_response({"items": items})


@routes.put("/api/admin/phone-routes/{number}")
async def set_phone_route(request: web.Request) -> web.Response:
    await require_user(request, Role.ADMIN)
    body = await read_body(request, PhoneRouteBody)
    admin = request.app[CONTEXT].require_accounts().admin
    route = await admin.set_phone_route(request.match_info["number"], body.user_id)
    return respond(PhoneRouteOut.model_validate(route))


@routes.delete("/api/admin/phone-routes/{number}")
async def delete_phone_route(request: web.Request) -> web.Response:
    await require_user(request, Role.ADMIN)
    admin = request.app[CONTEXT].require_accounts().admin
    await admin.delete_phone_route(request.match_info["number"])
    return web.Response(status=204)
