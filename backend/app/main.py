"""Application assembly: routes, middleware and lifecycle."""

import asyncio
import logging
from collections.abc import AsyncIterator
from pathlib import Path

from aiohttp import web

import exotel
from app.api import account, admin, auth, metrics, system
from app.context import CONTEXT, Context, build_context
from app.core.config import Settings
from app.core.env import BACKEND_DIR
from app.core.errors import NotFound
from app.core.runtime import InstrumentedExecutor, RuntimeSampler
from app.core.timer import TimerResolution
from app.middleware import MIDDLEWARES, remember_status
from app.websocket.handler import ws_handler

log = logging.getLogger(__name__)

WEB = BACKEND_DIR.parent / "web" / "dist"
MAX_BODY_BYTES = 64 * 1024
# Provider HTTP calls block a thread each, for as long as a reply streams.
PROVIDER_THREADS = 64
# Stopping must finish inside the container's 30-second grace period
# (`stop_grace_period` in compose.yaml), or the final metrics save is killed:
#   open connections  CONNECTION_SHUTDOWN_S  (aiohttp's default would be 60)
# + background work   CLEANUP_TIMEOUT_S      (call summaries, history saves)
# + metrics save      SHUTDOWN_SAVE_TIMEOUT_S in app/services/metrics.py
# A test keeps the sum, plus a margin, below the grace period.
CONNECTION_SHUTDOWN_S = 3.0
CLEANUP_TIMEOUT_S = 12

NOT_BUILT = """<!doctype html><meta charset=utf-8><title>EchoSaathi</title>
<h1>EchoSaathi</h1><p>The frontend has not been built yet.</p>
<pre>cd web
bun install
bun run build</pre><p>Then restart the server.</p>"""


async def index(_request: web.Request) -> web.StreamResponse:
    page = WEB / "index.html"
    if page.exists():
        return web.FileResponse(page, headers={"Cache-Control": "no-cache"})
    return web.Response(text=NOT_BUILT, content_type="text/html")


async def unknown_api(_request: web.Request) -> web.StreamResponse:
    """Without this, the static file route would answer, and not in JSON."""
    raise NotFound("Not found.")


def _sampler(context: Context, threads: InstrumentedExecutor) -> RuntimeSampler:
    pools = {"provider": lambda: (*threads.counts(), threads.max_workers)}
    translation = context.translation
    if translation is not None:
        # Every request it accepts holds one of its threads, so none ever waits.
        pools["translation"] = lambda: (translation.busy, 0, translation.max_concurrent)
    return RuntimeSampler(pools, cleanup_count=lambda: context.cleanup.count)


async def _lifecycle(app: web.Application) -> AsyncIterator[None]:
    # First in, last out: held for the whole run, given back even if startup fails
    # (aiohttp does not run cleanup when startup raises).
    timer = TimerResolution()
    timer.acquire()
    try:
        threads = InstrumentedExecutor(PROVIDER_THREADS, thread_name_prefix="provider")
        asyncio.get_running_loop().set_default_executor(threads)
        sampler = _sampler(app[CONTEXT], threads)
        await sampler.start()
        await app[CONTEXT].metrics.start()
        try:
            yield
        finally:
            await _stop(app, sampler)
    finally:
        timer.release()


async def _stop(app: web.Application, sampler: RuntimeSampler) -> None:
    await app[CONTEXT].cleanup.drain(CLEANUP_TIMEOUT_S)
    translation = app[CONTEXT].translation
    if translation is not None:
        translation.close()  # does not wait for a provider still answering
    await sampler.stop()
    await app[CONTEXT].metrics.stop()  # saves what is left, before the database closes
    accounts = app[CONTEXT].accounts
    if accounts is not None:
        await accounts.database.close()


async def _close_calls(app: web.Application) -> None:
    await app[CONTEXT].pages.close_all()


def make_app(settings: Settings | None = None, static: Path = WEB) -> web.Application:
    app = web.Application(middlewares=MIDDLEWARES, client_max_size=MAX_BODY_BYTES)
    app[CONTEXT] = build_context(settings or Settings.from_env())
    app.cleanup_ctx.append(_lifecycle)
    app.on_shutdown.append(_close_calls)
    app.on_response_prepare.append(remember_status)
    for module in (auth, account, admin, metrics, system):
        app.add_routes(module.routes)
    app.router.add_route("*", "/api/{path:.*}", unknown_api)
    app.router.add_get("/ws", ws_handler)
    # Telephony pilot: answers 503 unless EXOTEL_WS_TOKEN is set.
    app.router.add_get("/exotel/ws", exotel.ws_handler)
    # Some Exotel consoles drop a query string, so the token may be in the path.
    app.router.add_get("/exotel/ws/{token}", exotel.ws_handler)
    app.router.add_get("/", index)
    if static.exists():
        app.router.add_static("/", static, show_index=False, follow_symlinks=False)
    return app
