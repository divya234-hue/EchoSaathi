"""Health, metrics and the public client configuration."""

import asyncio
import hmac
import logging

from aiohttp import web
from prometheus_client import generate_latest

from app.api.security import bearer_token
from app.context import CONTEXT
from app.core.errors import NotFound, Unauthorized
from app.db.engine import expected_revision

log = logging.getLogger(__name__)
routes = web.RouteTableDef()

READY_TIMEOUT_S = 3


@routes.get("/healthz")
async def healthz(_request: web.Request) -> web.Response:
    """The process is running. Does not check anything that a restart cannot fix."""
    return web.json_response({"status": "ok"})


@routes.get("/readyz")
async def readyz(request: web.Request) -> web.Response:
    """The process can serve requests. Providers are excluded: probing them costs credits."""
    accounts = request.app[CONTEXT].accounts
    if accounts is None:
        return web.json_response({"status": "ok", "database": "disabled"})
    try:
        async with asyncio.timeout(READY_TIMEOUT_S):
            await accounts.database.ping()
            revision = await accounts.database.schema_revision()
        # Cached after the first call; the first reads the migration files.
        expected = await asyncio.to_thread(expected_revision)
    except Exception:
        log.exception("readiness.database_failed")
        return web.json_response({"status": "unavailable", "database": "failed"}, status=503)
    if revision != expected:
        # Serving with an older schema fails on the first query that needs the new
        # one, so the server is not ready. Revisions go to the log, not the answer.
        log.error("readiness.schema_outdated", extra={"found": revision, "expected": expected})
        body = {"status": "unavailable", "database": "ok", "schema": "outdated"}
        return web.json_response(body, status=503)
    return web.json_response({"status": "ok", "database": "ok", "schema": "ok"})


@routes.get("/metrics")
async def prometheus(request: web.Request) -> web.Response:
    expected = request.app[CONTEXT].settings.metrics_token
    if not expected:
        raise NotFound("Not found.")
    if not hmac.compare_digest((bearer_token(request) or "").encode(), expected.encode()):
        raise Unauthorized("Invalid metrics token.")
    return web.Response(body=generate_latest(), content_type="text/plain", charset="utf-8")


@routes.get("/api/config")
async def client_config(request: web.Request) -> web.Response:
    settings = request.app[CONTEXT].settings
    return web.json_response(
        {
            "auth_required": settings.auth_required,
            "registration_open": settings.auth_required and settings.registration_open,
        }
    )
