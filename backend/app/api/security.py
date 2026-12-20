"""Who is calling, from where, and whether the browser request is our own page's."""

from urllib.parse import urlsplit

from aiohttp import web

from app.context import CONTEXT
from app.core.config import LOOPBACK_HOSTS
from app.core.errors import Forbidden, Unauthorized
from app.db.models import Role
from app.services.auth import Principal


def client_ip(request: web.Request) -> str:
    """The peer address, or the one added by our own proxy when TRUST_PROXY=1."""
    if request.app[CONTEXT].settings.trust_proxy:
        # The last entry is written by the proxy; earlier ones come from the client.
        forwarded = request.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
        if forwarded:
            return forwarded[:64]
    return request.remote or "unknown"


def check_origin(request: web.Request) -> None:
    """Refuse browser requests that another website started.

    Browsers always send Origin on WebSocket and cross-site POST requests. Other
    clients may omit it; they hold no cookies to abuse.
    """
    settings = request.app[CONTEXT].settings
    if not settings.auth_required and settings.loopback_only:
        # Stops DNS rebinding, where a hostile domain resolves to 127.0.0.1.
        if urlsplit(f"//{request.host}").hostname not in LOOPBACK_HOSTS:
            raise Forbidden("Unexpected Host header.", code="host_not_allowed")
    origin = request.headers.get("Origin")
    if origin is None or origin in settings.allowed_origins:
        return
    if urlsplit(origin).netloc != request.host:
        raise Forbidden("Origin not allowed.", code="origin_not_allowed")


def bearer_token(request: web.Request) -> str | None:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


async def require_user(request: web.Request, role: Role = Role.USER) -> Principal:
    auth = request.app[CONTEXT].require_accounts().auth
    token = bearer_token(request)
    if token is None:
        raise Unauthorized("Sign in to continue.", headers={"WWW-Authenticate": "Bearer"})
    principal = await auth.authenticate(auth.decode(token))
    if not Role(principal.user.role).includes(role):
        raise Forbidden("You do not have access to this.")
    return principal
