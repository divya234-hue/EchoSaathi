"""Passwords, access tokens, refresh tokens and WebSocket tickets."""

import asyncio
import hashlib
import secrets
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.core.errors import Unauthorized

ISSUER = "echosaathi"
AUDIENCE = "echosaathi-api"
ALGORITHM = "HS256"

_hasher = PasswordHasher()  # Argon2id with the library's recommended cost
# Each hash uses tens of MiB, so the pool size also caps memory during a login flood.
_hash_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="argon2")
# Verified when the account does not exist, so both cases take the same time.
_DUMMY_HASH = _hasher.hash(secrets.token_hex(16))


async def hash_password(password: str) -> str:
    return await asyncio.get_running_loop().run_in_executor(_hash_pool, _hasher.hash, password)


async def verify_password(stored: str | None, password: str) -> bool:
    def check() -> bool:
        try:
            return _hasher.verify(stored or _DUMMY_HASH, password)
        except (VerificationError, InvalidHashError):
            return False

    valid = await asyncio.get_running_loop().run_in_executor(_hash_pool, check)
    return valid and stored is not None


@dataclass(frozen=True)
class AccessClaims:
    user_id: uuid.UUID
    session_id: uuid.UUID


def create_access_token(secret: str, user_id: uuid.UUID, session_id: uuid.UUID, ttl_s: int) -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": str(user_id),
            "sid": str(session_id),
            "iat": now,
            "exp": now + timedelta(seconds=ttl_s),
        },
        secret,
        algorithm=ALGORITHM,
    )


def decode_access_token(secret: str, token: str) -> AccessClaims:
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=[ALGORITHM],
            audience=AUDIENCE,
            issuer=ISSUER,
            options={"require": ["exp", "iat", "sub", "sid"]},
        )
        return AccessClaims(uuid.UUID(claims["sub"]), uuid.UUID(claims["sid"]))
    except jwt.ExpiredSignatureError:
        raise Unauthorized("Your session has expired.", code="token_expired") from None
    except (jwt.InvalidTokenError, ValueError):
        raise Unauthorized("Invalid access token.", code="invalid_token") from None


def new_refresh_token() -> str:
    return secrets.token_urlsafe(48)


def hash_refresh_token(token: str) -> str:
    # A fast hash is right here: the token is 384 random bits, not a password.
    return hashlib.sha256(token.encode()).hexdigest()


class TicketStore:
    """Single-use, short-lived proof that a browser may open a WebSocket.

    Browsers cannot set an Authorization header on a WebSocket. A ticket avoids
    putting the access token anywhere a proxy might log it.
    """

    def __init__(self, ttl_s: float = 30, clock: Callable[[], float] = time.monotonic) -> None:
        self._ttl, self._clock = ttl_s, clock
        self._tickets: dict[str, tuple[float, AccessClaims]] = {}

    def issue(self, claims: AccessClaims) -> str:
        now = self._clock()
        self._tickets = {k: v for k, v in self._tickets.items() if v[0] > now}
        ticket = secrets.token_urlsafe(32)
        self._tickets[ticket] = (now + self._ttl, claims)
        return ticket

    def redeem(self, ticket: str) -> AccessClaims:
        found = self._tickets.pop(ticket, None)
        if found is None or found[0] <= self._clock():
            raise Unauthorized("Invalid or expired connection ticket.", code="invalid_ticket")
        return found[1]
