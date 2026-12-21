"""Saved conversations and phone calls. Every query is limited to one user."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, delete, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import NotFound
from app.db.engine import Database
from app.db.models import Conversation, Message, PhoneCall, User


@dataclass(frozen=True)
class Page[T]:
    items: Sequence[T]
    total: int


@dataclass(frozen=True)
class FinishedCall:
    channel: str
    started_at: datetime
    ended_at: datetime
    lines: Sequence[dict[str, Any]]
    summary: dict[str, Any]


@dataclass(frozen=True)
class ConversationFilter:
    text: str = ""
    since: datetime | None = None  # included
    until: datetime | None = None  # not included

    def conditions(self) -> list[ColumnElement[bool]]:
        found: list[ColumnElement[bool]] = []
        if self.since:
            found.append(Conversation.started_at >= self.since)
        if self.until:
            found.append(Conversation.started_at < self.until)
        if self.text:
            # Fields are read out of the JSON, where other scripts are stored escaped.
            fields = [Conversation.summary[key].as_string() for key in ("who", "agreed", "next")]
            said = exists().where(
                Message.conversation_id == Conversation.id,
                Message.text.icontains(self.text, autoescape=True),
            )
            found.append(or_(*(f.icontains(self.text, autoescape=True) for f in fields), said))
        return found


class HistoryService:
    def __init__(self, database: Database) -> None:
        self._db = database

    async def save(self, user_id: uuid.UUID, call: FinishedCall) -> uuid.UUID | None:
        """Store a finished call if its user keeps history. Returns its id if stored."""
        async with self._db.session() as db:
            if not await self._keeps_history(db, user_id):
                return None
            row = Conversation(
                user_id=user_id,
                channel=call.channel,
                started_at=call.started_at,
                ended_at=call.ended_at,
                turns=sum(1 for line in call.lines if line["who"] == "caller"),
                summary=call.summary,
                messages=[
                    Message(
                        position=i,
                        speaker=line["who"],
                        text=line["text"],
                        lang=line.get("lang"),
                        translation=line.get("translation"),
                        translation_lang=line.get("translation_lang"),
                    )
                    for i, line in enumerate(call.lines)
                ],
            )
            db.add(row)
            await db.flush()
            return row.id

    @staticmethod
    async def _keeps_history(db: AsyncSession, user_id: uuid.UUID) -> bool:
        """Ask in the same transaction as the write, never earlier.

        The row is locked, so turning history off either waits for the write or
        prevents it. A deleted user keeps nothing.
        """
        keeps = select(User.save_history).where(User.id == user_id).with_for_update(read=True)
        return bool(await db.scalar(keeps))

    async def update_summary(
        self, user_id: uuid.UUID, conversation_id: uuid.UUID, summary: dict[str, Any]
    ) -> None:
        """Improve a saved summary, unless the user has turned history off meanwhile."""
        async with self._db.session() as db:
            await db.execute(
                update(Conversation)
                .where(
                    Conversation.id == conversation_id,
                    Conversation.user_id == user_id,
                    exists().where(User.id == user_id, User.save_history),
                )
                .values(summary=summary)
            )

    async def conversations(
        self,
        user_id: uuid.UUID,
        limit: int,
        offset: int,
        wanted: ConversationFilter = ConversationFilter(),
    ) -> Page[Conversation]:
        return await self._page(Conversation, user_id, limit, offset, *wanted.conditions())

    async def phone_calls(self, user_id: uuid.UUID, limit: int, offset: int) -> Page[PhoneCall]:
        return await self._page(PhoneCall, user_id, limit, offset)

    async def _page[T: (Conversation, PhoneCall)](
        self,
        model: type[T],
        user_id: uuid.UUID,
        limit: int,
        offset: int,
        *conditions: ColumnElement[bool],
    ) -> Page[T]:
        async with self._db.session() as db:
            total = await db.scalar(
                select(func.count()).select_from(model).where(model.user_id == user_id, *conditions)
            )
            rows = await db.scalars(
                select(model)
                .where(model.user_id == user_id, *conditions)
                .order_by(model.started_at.desc(), model.id)
                .limit(limit)
                .offset(offset)
            )
            return Page(rows.all(), total or 0)

    async def conversation(self, user_id: uuid.UUID, conversation_id: uuid.UUID) -> Conversation:
        async with self._db.session() as db:
            row = await db.scalar(
                select(Conversation)
                .options(selectinload(Conversation.messages))
                .where(Conversation.id == conversation_id, Conversation.user_id == user_id)
            )
        # The same answer for "missing" and "someone else's": ids are not confirmed.
        if row is None:
            raise NotFound("Conversation not found.")
        return row

    async def delete_conversation(self, user_id: uuid.UUID, conversation_id: uuid.UUID) -> None:
        async with self._db.session() as db:
            deleted = await db.scalar(
                delete(Conversation)
                .where(Conversation.id == conversation_id, Conversation.user_id == user_id)
                .returning(Conversation.id)
            )
        if deleted is None:
            raise NotFound("Conversation not found.")

    async def record_phone_call(self, call: PhoneCall) -> bool:
        """Store a finished call if its user keeps history. Returns whether it was stored.

        Every call record, in either direction, must be written through here.
        """
        async with self._db.session() as db:
            if not await self._keeps_history(db, call.user_id):
                return False
            db.add(call)
            return True
