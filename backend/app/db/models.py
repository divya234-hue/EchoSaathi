"""Tables. Every user-owned row carries `user_id` and is deleted with the user.

The two metric tables are not user-owned: they hold per-minute aggregates only.
"""

import enum
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    MetaData,
    SmallInteger,
    String,
    Table,
    Text,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import Float, Integer


def utcnow() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware everywhere, including SQLite, which drops the offset."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("naive datetime")
        return value.astimezone(UTC) if value else None

    def process_result_value(self, value: Any, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_N_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class Role(enum.StrEnum):
    """Each role includes the permissions of the ones before it."""

    USER = "user"
    OPERATOR = "operator"  # may also listen through the server's own microphone
    ADMIN = "admin"  # may also manage users and phone routes

    def includes(self, other: "Role") -> bool:
        order = list(Role)
        return order.index(self) >= order.index(other)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('user', 'operator', 'admin')", name="role"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16), default=Role.USER.value)
    is_active: Mapped[bool] = mapped_column(default=True)
    # Off by default: a transcript also holds another person's words.
    save_history: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class RefreshToken(Base):
    """One issued refresh token. Rotation adds a new row to the same session."""

    __tablename__ = "refresh_tokens"
    __table_args__ = (
        Index(None, "session_id"),
        Index(None, "user_id"),
        Index(None, "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID]
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    rotated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        CheckConstraint("channel IN ('server', 'talk', 'phone')", name="channel"),
        Index(None, "user_id", "started_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    channel: Mapped[str] = mapped_column(String(16))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime)
    ended_at: Mapped[datetime] = mapped_column(UTCDateTime)
    turns: Mapped[int] = mapped_column(default=0)
    summary: Mapped[dict[str, Any] | None] = mapped_column(JSON)

    messages: Mapped[list["Message"]] = relationship(
        order_by="Message.position", cascade="all, delete-orphan", passive_deletes=True
    )


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint("speaker IN ('caller', 'me')", name="speaker"),
        UniqueConstraint("conversation_id", "position"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    position: Mapped[int]
    speaker: Mapped[str] = mapped_column(String(8))
    text: Mapped[str] = mapped_column(Text)
    lang: Mapped[str | None] = mapped_column(String(16))
    # Phase 4: the line translated for the user, kept beside the original.
    translation: Mapped[str | None] = mapped_column(Text)
    translation_lang: Mapped[str | None] = mapped_column(String(16))


class PhoneCall(Base):
    __tablename__ = "phone_calls"
    __table_args__ = (Index(None, "user_id", "started_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    provider_call_id: Mapped[str] = mapped_column(String(64), default="")
    caller_masked: Mapped[str] = mapped_column(String(16))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime)
    ended_at: Mapped[datetime] = mapped_column(UTCDateTime)
    end_reason: Mapped[str] = mapped_column(String(32))


class PhoneRoute(Base):
    """Which user answers calls to one of the operator's own phone numbers."""

    __tablename__ = "phone_routes"

    number: Mapped[str] = mapped_column(String(20), primary_key=True)  # digits only
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )


# Telemetry histogram buckets per row: `app.core.telemetry.BOUNDS_MS` plus one for
# values above the last bound. Changing the bounds means a new `bucket_version`.
BUCKET_COUNT = 41
BUCKET_COLUMNS = tuple(f"b{index:02d}" for index in range(BUCKET_COUNT))

# One minute of one telemetry series for one pair of allowlisted dimension values.
# No user, conversation, language, text or phone number can appear here: the series
# and dimensions come from `app.core.telemetry.SERIES`, and nothing links to users.
# Buckets are columns, not JSON, so the database can add them up for a whole window.
metric_minutes = Table(
    "metric_minutes",
    Base.metadata,
    Column("minute", BigInteger, primary_key=True),  # UTC minutes since 1970
    Column("series", String(32), primary_key=True),
    Column("dim_a", String(24), primary_key=True),
    Column("dim_b", String(24), primary_key=True),
    Column("count", BigInteger, nullable=False),
    Column("sum_value", Float, nullable=False),
    Column("max_value", Float, nullable=False),
    Column("last_value", Float, nullable=False),
    Column("bucket_version", SmallInteger, nullable=False),
    *(Column(name, Integer, nullable=False) for name in BUCKET_COLUMNS),
    Index(None, "series", "minute"),
)

# Which minutes this process has already saved, written in the same transaction as
# the minutes themselves: a retry after an unclear commit cannot add them twice.
metric_flushes = Table(
    "metric_flushes",
    Base.metadata,
    Column("id", String(48), primary_key=True),  # process id : minute
    Column("minute", BigInteger, nullable=False),
    Index(None, "minute"),
)
