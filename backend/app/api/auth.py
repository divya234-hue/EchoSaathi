"""Sign-up, sign-in and session endpoints.

The access token is returned in the body and kept in memory by the page. The
refresh token is only ever in an HttpOnly, SameSite=Strict cookie that is sent to
these endpoints alone.
"""

from aiohttp import web

from app.api.schemas import LoginBody, RegisterBody, UserOut, read_body, respond
from app.api.security import check_origin, client_ip, require_user
from app.context import CONTEXT
from app.core.errors import Forbidden, Unauthorized
from app.services.auth import TokenPair, normalise_email

COOKIE = "echosaathi_refresh"
COOKIE_PATH = "/api/auth"
CSRF_HEADER = "X-Requested-With"
MINUTE, HOUR = 60, 3600

routes = web.RouteTableDef()


def _check_csrf(request: web.Request) -> None:
    """A custom header forces a CORS preflight, which this server never approves."""
    check_origin(request)
    if request.headers.get(CSRF_HEADER) != "echosaathi":
        raise Forbidden("Missing request header.", code="csrf")


def _signed_in(request: web.Request, pair: TokenPair, status: int = 200) -> web.Response:
    settings = request.app[CONTEXT].settings
    response = web.json_response(
        {
            "access_token": pair.access_token,
            "expires_in": settings.access_token_ttl_s,
            "user": UserOut.model_validate(pair.user).model_dump(mode="json"),
        },
        status=status,
    )
    response.set_cookie(
        COOKIE,
        pair.refresh_token,
        max_age=settings.refresh_token_ttl_s,
        path=COOKIE_PATH,
        httponly=True,
        samesite="Strict",
        secure=settings.cookie_secure or request.secure,
    )
    return response


def _clear_cookie(response: web.Response) -> web.Response:
    response.del_cookie(COOKIE, path=COOKIE_PATH)
    return response


@routes.post("/api/auth/register")
async def register(request: web.Request) -> web.Response:
    context = request.app[CONTEXT]
    auth = context.require_accounts().auth
    check_origin(request)
    context.limiter.check(f"register:{client_ip(request)}", limit=10, window_s=HOUR)
    body = await read_body(request, RegisterBody)
    return _signed_in(request, await auth.register(body.email, body.password), status=201)


@routes.post("/api/auth/login")
async def login(request: web.Request) -> web.Response:
    context = request.app[CONTEXT]
    auth = context.require_accounts().auth
    check_origin(request)
    ip = client_ip(request)
    context.limiter.check(f"login:{ip}", limit=20, window_s=MINUTE)
    body = await read_body(request, LoginBody)
    email = normalise_email(body.email)
    # Keyed by address and account, so a stranger cannot lock someone else out.
    context.limiter.check(f"login:{ip}:{email}", limit=5, window_s=MINUTE)
    return _signed_in(request, await auth.login(email, body.password))


@routes.post("/api/auth/refresh")
async def refresh(request: web.Request) -> web.Response:
    context = request.app[CONTEXT]
    auth = context.require_accounts().auth
    _check_csrf(request)
    context.limiter.check(f"refresh:{client_ip(request)}", limit=60, window_s=MINUTE)
    token = request.cookies.get(COOKIE)
    if not token:
        raise Unauthorized("Sign in to continue.", code="not_signed_in")
    return _signed_in(request, await auth.refresh(token))


@routes.post("/api/auth/logout")
async def logout(request: web.Request) -> web.Response:
    context = request.app[CONTEXT]
    auth = context.require_accounts().auth
    _check_csrf(request)
    if token := request.cookies.get(COOKIE):
        session_id = await auth.logout(token)
        if session_id:
            await context.pages.disconnect(session_id=session_id)
    return _clear_cookie(web.Response(status=204))


@routes.post("/api/auth/logout-all")
async def logout_all(request: web.Request) -> web.Response:
    context = request.app[CONTEXT]
    principal = await require_user(request)
    await context.require_accounts().auth.revoke_user(principal.user.id)
    await context.pages.disconnect(user_id=principal.user.id)
    return _clear_cookie(web.Response(status=204))


@routes.get("/api/me")
async def me(request: web.Request) -> web.Response:
    return respond(UserOut.model_validate((await require_user(request)).user))
