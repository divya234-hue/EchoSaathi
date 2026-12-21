"""The engineering metrics API: administrators only, enforced here on the server."""

from aiohttp import web

from app.api.schemas import MetricSeriesQuery, MetricsQuery, read_query
from app.api.security import require_user
from app.context import CONTEXT
from app.db.models import Role

routes = web.RouteTableDef()


@routes.get("/api/admin/metrics")
async def overview(request: web.Request) -> web.Response:
    """Every series over a window. 404 when sign-in is off, like every admin route."""
    await require_user(request, Role.ADMIN)
    query = read_query(request, MetricsQuery)
    return web.json_response(await request.app[CONTEXT].metrics.overview(query.window))


@routes.get("/api/admin/metrics/series")
async def series(request: web.Request) -> web.Response:
    await require_user(request, Role.ADMIN)
    query = read_query(request, MetricSeriesQuery)
    history = request.app[CONTEXT].metrics
    return web.json_response(await history.series(query.name, query.window, query.a, query.b))
