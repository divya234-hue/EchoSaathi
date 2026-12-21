"""Applied to every request: identity, logging, limits, errors and headers."""

import asyncio
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable

from aiohttp import web

from app.api.security import client_ip
from app.context import CONTEXT
from app.core import metrics, telemetry
from app.core.errors import AppError
from app.core.logging import request_id

log = logging.getLogger("app.http")
Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]

_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{8,64}")

CONTENT_SECURITY_POLICY = "; ".join(
    (
        "default-src 'self'",
        # The audio worklet is loaded from a blob: URL that the page creates.
        "script-src 'self' blob:",
        "worker-src 'self' blob:",
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
        "font-src 'self' https://fonts.gstatic.com",
        "img-src 'self' data:",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    )
)
HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "microphone=(self), camera=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}


def _route(request: web.Request) -> str:
    """The route template, never the URL: paths can hold identifiers or a token."""
    resource = request.match_info.route.resource
    return resource.canonical if resource else "unmatched"


def _error(request: web.Request, error: AppError) -> web.Response:
    body = {"error": {"code": error.code, "message": error.message, "request_id": request_id.get()}}
    return web.json_response(body, status=error.status, headers=error.headers)


# The status of a response that was already sent when its handler was cancelled.
PREPARED_STATUS = web.RequestKey("prepared_status", int)
# What a request is recorded as when the client left before any answer was sent.
CLIENT_CLOSED = 499


async def remember_status(request: web.Request, response: web.StreamResponse) -> None:
    """`on_response_prepare`: a WebSocket's 101 is known before its handler ends."""
    request[PREPARED_STATUS] = response.status


@web.middleware
async def observe(request: web.Request, handler: Handler) -> web.StreamResponse:
    supplied = request.headers.get("X-Request-ID", "")
    rid = supplied if _REQUEST_ID.fullmatch(supplied) else uuid.uuid4().hex
    token = request_id.set(rid)
    started, status = time.monotonic(), 500
    try:
        response = await handler(request)
        status = response.status
        if not response.prepared:
            response.headers["X-Request-ID"] = rid
        return response
    except web.HTTPException as error:
        status = error.status
        raise
    except asyncio.CancelledError:
        # aiohttp cancels the handler when the client goes away, which is how every
        # WebSocket ends. That is not a server error.
        status = request.get(PREPARED_STATUS, CLIENT_CLOSED)
        raise
    finally:
        route, elapsed = _route(request), time.monotonic() - started
        metrics.http_requests.labels(request.method, route, str(status)).inc()
        telemetry.record("http_requests", a=telemetry.area(route), b=telemetry.status_class(status))
        if status != 101:  # a WebSocket lasts as long as its call
            metrics.http_seconds.labels(route).observe(elapsed)
        level = logging.DEBUG if route in {"/healthz", "/readyz", "/metrics"} else logging.INFO
        log.log(
            level,
            "http.request",
            extra={
                "method": request.method,
                "route": route,
                "status": status,
                "duration_ms": round(elapsed * 1000),
            },
        )
        request_id.reset(token)


@web.middleware
async def secure_headers(request: web.Request, handler: Handler) -> web.StreamResponse:
    response = await handler(request)
    if response.prepared:
        return response
    for name, value in HEADERS.items():
        response.headers.setdefault(name, value)
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    if request.app[CONTEXT].settings.production:
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    return response


@web.middleware
async def handle_errors(request: web.Request, handler: Handler) -> web.StreamResponse:
    try:
        if request.path.startswith("/api/"):
            request.app[CONTEXT].limiter.check(f"api:{client_ip(request)}", 300, 60)
        return await handler(request)
    except AppError as error:
        return _error(request, error)
    except web.HTTPException as error:
        if not request.path.startswith("/api/") or error.status < 400:
            raise
        return _error(
            request, AppError(error.reason, code=f"http_{error.status}", status=error.status)
        )
    except Exception:
        log.exception("http.unhandled")
        return _error(request, AppError("Something went wrong.", code="internal_error", status=500))


# Outermost first.
MIDDLEWARES = (observe, secure_headers, handle_errors)
