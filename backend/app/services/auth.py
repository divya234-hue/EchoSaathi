"""Accounts and sign-in sessions."""

import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import security
from app.core.config import Settings
from app.core.errors import Conflict, Forbidden, Unauthorized, ValidationFailed
from app.db.engine import Database
from app.db.models import RefreshToken, User, utcnow

log = logging.getLogger(__name__)

_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s.]+")


def normalise_email(value: str) -> str:
    email = value.strip().lower()
    if len(email) > 254 or not _EMAIL.fullmatch(email):
        raise ValidationFailed("Enter a valid email address.", code="invalid_email")
    return email


@dataclass(frozen=True)
class Principal:
    """The signed-in user and the session they signed in with."""

    user: User
    session_id: uuid.UUID


@dataclass(frozen=True)
class TokenPair:
    user: User
    access_token: str
    refresh_token: str


class AuthService:
    def __init__(self, database: Database, settings: Settings) -> None:
        self._db, self._settings = database, settings

    async def register(self, email: str, password: str) -> TokenPair:
        if not self._settings.registration_open:
            raise Forbidden("Registration is closed.", code="registration_closed")
        user = await self.create_user(email, password)
        async with self._db.session() as db:
            return self._issue(db, user, uuid.uuid4())

    async def create_user(self, email: str, password: str) -> User:
        address = normalise_email(email)
        user = User(email=address, password_hash=await security.hash_password(password))
        try:
            async with self._db.session() as db:
                db.add(user)
        except IntegrityError:
            raise Conflict(
                "An account with this email already exists.", code="email_taken"
            ) from None
        log.info("auth.registered", extra={"user_id": str(user.id)})
        return user

    async def login(self, email: str, password: str) -> TokenPair:
        async with self._db.session() as db:
            user = await db.scalar(select(User).where(User.email == email.strip().lower()))
        # Verified outside the transaction: hashing is slow and needs no connection.
        valid = await security.verify_password(user.password_hash if user else None, password)
        if not valid or user is None or not user.is_active:
            log.warning("auth.login_failed")
            raise Unauthorized("Incorrect email or password.", code="invalid_credentials")
        async with self._db.session() as db:
            await db.execute(delete(RefreshToken).where(RefreshToken.expires_at < utcnow()))
            return self._issue(db, user, uuid.uuid4())

    async def refresh(self, token: str) -> TokenPair:
        """Exchange a refresh token for a new pair. Each token works once."""
        now = utcnow()
        async with self._db.session() as db:
            row = await db.scalar(
                select(RefreshToken).where(
                    RefreshToken.token_hash == security.hash_refresh_token(token)
                )
            )
            if row is None or row.revoked_at or row.expires_at <= now:
                raise _session_expired()
            # The condition makes rotation atomic: of two simultaneous requests,
            # one rotates and the other sees a token that was just rotated.
            claimed = await db.scalar(
                update(RefreshToken)
                .where(RefreshToken.id == row.id, RefreshToken.rotated_at.is_(None))
                .values(rotated_at=now)
                .returning(RefreshToken.id)
            )
            if claimed is None:
                await db.refresh(row)
            if claimed is not None or self._recently(row.rotated_at, now):
                user = await db.get(User, row.user_id)
                if user is None or not user.is_active:
                    raise _session_expired()
                return self._issue(db, user, row.session_id)
            # An old token came back: someone copied it. End the whole session.
            await self._revoke(db, RefreshToken.session_id == row.session_id)
        # Raised after the transaction, so the revocation is committed.
        log.warning("auth.refresh_reuse", extra={"user_id": str(row.user_id)})
        raise _session_expired()

    def _recently(self, moment: datetime | None, now: datetime) -> bool:
        grace = timedelta(seconds=self._settings.refresh_reuse_grace_s)
        return moment is not None and now - moment < grace

    async def authenticate(self, claims: security.AccessClaims) -> Principal:
        """Check the live session, so signing out or disabling takes effect at once."""
        async with self._db.session() as db:
            user = await db.scalar(
                select(User)
                .join(RefreshToken, RefreshToken.user_id == User.id)
                .where(
                    User.id == claims.user_id,
                    User.is_active,
                    RefreshToken.session_id == claims.session_id,
                    RefreshToken.revoked_at.is_(None),
                    RefreshToken.rotated_at.is_(None),
                    RefreshToken.expires_at > utcnow(),
                )
                .limit(1)
            )
        if user is None:
            raise _session_expired()
        return Principal(user, claims.session_id)

    def decode(self, access_token: str) -> security.AccessClaims:
        return security.decode_access_token(self._settings.jwt_secret, access_token)

    async def logout(self, refresh_token: str) -> uuid.UUID | None:
        """End the session this token belongs to. Returns its id, if there was one."""
        async with self._db.session() as db:
            session_id = await db.scalar(
                select(RefreshToken.session_id).where(
                    RefreshToken.token_hash == security.hash_refresh_token(refresh_token)
                )
            )
            if session_id is not None:
                await self._revoke(db, RefreshToken.session_id == session_id)
            return session_id

    async def revoke_user(self, user_id: uuid.UUID) -> None:
        async with self._db.session() as db:
            await self._revoke(db, RefreshToken.user_id == user_id)

    async def set_save_history(self, user_id: uuid.UUID, enabled: bool) -> User:
        async with self._db.session() as db:
            user = await db.get_one(User, user_id)
            user.save_history = enabled
            return user

    async def delete_account(self, user: User, password: str) -> None:
        if not await security.verify_password(user.password_hash, password):
            raise Forbidden("Incorrect password.", code="wrong_password")
        async with self._db.session() as db:
            await db.execute(delete(User).where(User.id == user.id))
        log.info("auth.account_deleted", extra={"user_id": str(user.id)})

    @staticmethod
    async def _revoke(db: AsyncSession, condition: ColumnElement[bool]) -> None:
        await db.execute(
            update(RefreshToken)
            .where(condition, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=utcnow())
        )

    def _issue(self, db: AsyncSession, user: User, session_id: uuid.UUID) -> TokenPair:
        token = security.new_refresh_token()
        db.add(
            RefreshToken(
                session_id=session_id,
                user_id=user.id,
                token_hash=security.hash_refresh_token(token),
                expires_at=utcnow() + timedelta(seconds=self._settings.refresh_token_ttl_s),
            )
        )
        access = security.create_access_token(
            self._settings.jwt_secret, user.id, session_id, self._settings.access_token_ttl_s
        )
        return TokenPair(user, access, token)


def _session_expired() -> Unauthorized:
    return Unauthorized("Your session has expired. Sign in again.", code="session_expired")
