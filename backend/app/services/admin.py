"""User management and phone number routing."""

import uuid

from sqlalchemy import delete, func, select

from app.core.errors import Conflict, NotFound, ValidationFailed
from app.db.engine import Database
from app.db.models import PhoneRoute, Role, User
from app.services.history import Page

NATIONAL_DIGITS = 10  # an Indian number without its country code


def normalise_number(value: str) -> str:
    """Digits only, without a trunk or international 0 prefix."""
    return "".join(ch for ch in value if ch.isascii() and ch.isdigit()).lstrip("0")


class AdminService:
    def __init__(self, database: Database) -> None:
        self._db = database

    async def users(self, limit: int, offset: int) -> Page[User]:
        async with self._db.session() as db:
            total = await db.scalar(select(func.count()).select_from(User))
            rows = await db.scalars(
                select(User).order_by(User.created_at, User.id).limit(limit).offset(offset)
            )
            return Page(rows.all(), total or 0)

    async def update_user(
        self, actor: User, user_id: uuid.UUID, role: Role | None, is_active: bool | None
    ) -> User:
        if actor.id == user_id:
            # Otherwise the last admin could lock everyone out.
            raise Conflict("You cannot change your own role or status.", code="self_change")
        async with self._db.session() as db:
            user = await db.get(User, user_id)
            if user is None:
                raise NotFound("User not found.")
            if role is not None:
                user.role = role.value
            if is_active is not None:
                user.is_active = is_active
            return user

    async def set_role(self, email: str, role: Role) -> User:
        async with self._db.session() as db:
            user = await db.scalar(select(User).where(User.email == email.strip().lower()))
            if user is None:
                raise NotFound("User not found.")
            user.role = role.value
            return user

    async def phone_routes(self) -> list[PhoneRoute]:
        async with self._db.session() as db:
            return list(await db.scalars(select(PhoneRoute).order_by(PhoneRoute.number)))

    async def set_phone_route(self, number: str, user_id: uuid.UUID) -> PhoneRoute:
        digits = normalise_number(number)
        if not 8 <= len(digits) <= 15:
            raise ValidationFailed("Enter a full phone number.", code="invalid_number")
        async with self._db.session() as db:
            if await db.get(User, user_id) is None:
                raise NotFound("User not found.")
            return await db.merge(PhoneRoute(number=digits, user_id=user_id))

    async def delete_phone_route(self, number: str) -> None:
        async with self._db.session() as db:
            deleted = await db.scalar(
                delete(PhoneRoute)
                .where(PhoneRoute.number == normalise_number(number))
                .returning(PhoneRoute.number)
            )
        if deleted is None:
            raise NotFound("Phone route not found.")

    async def phone_owner(self, dialled: str) -> uuid.UUID | None:
        """Who answers this number, matching with or without a country code."""
        digits = normalise_number(dialled)
        if len(digits) < NATIONAL_DIGITS:
            return None
        async with self._db.session() as db:
            exact = await db.get(PhoneRoute, digits)
            if exact is not None:
                return exact.user_id
            national = digits[-NATIONAL_DIGITS:]
            matches = list(
                await db.scalars(
                    select(PhoneRoute).where(PhoneRoute.number.endswith(national)).limit(2)
                )
            )
        # An ambiguous match must never guess whose call it is.
        return matches[0].user_id if len(matches) == 1 else None
