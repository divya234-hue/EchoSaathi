"""Which pages and phone calls are live, and whose they are.

This replaces the original module globals that tied a phone call to whichever
page connected last. Every lookup takes an owner, so one user's call cannot
reach another user's page.
"""

import asyncio
import uuid
from typing import TYPE_CHECKING

from app.core import metrics, telemetry

if TYPE_CHECKING:
    from app.websocket.call import Call

# The single implicit user when sign-in is turned off.
LOCAL_OWNER = "local"


def owner_key(user_id: uuid.UUID | None) -> str:
    return str(user_id) if user_id else LOCAL_OWNER


class PageRegistry:
    def __init__(self, max_per_owner: int, max_phone_calls: int) -> None:
        self._max_per_owner = max_per_owner
        self._max_phone_calls = max_phone_calls
        self._pages: dict[str, list[Call]] = {}
        self._phone_calls = 0

    def add(self, call: "Call") -> "Call | None":
        """Register a page. Returns the owner's oldest page if they now have too many."""
        pages = self._pages.setdefault(call.owner, [])
        pages.append(call)
        metrics.ws_connections.labels("page").inc()
        self._count_pages()
        return pages[0] if len(pages) > self._max_per_owner else None

    def remove(self, call: "Call") -> None:
        pages = self._pages.get(call.owner, [])
        if call not in pages:
            return
        pages.remove(call)
        if not pages:
            del self._pages[call.owner]
        metrics.ws_connections.labels("page").dec()
        self._count_pages()

    def _count_pages(self) -> None:
        telemetry.record("pages_open", sum(len(pages) for pages in self._pages.values()))

    def has_pages(self) -> bool:
        return bool(self._pages)

    def available_for_phone(self, owner: str) -> "Call | None":
        """The owner's newest page, unless it is finished or already on a call."""
        pages = self._pages.get(owner)
        if not pages or pages[-1].ended or pages[-1].carrier is not None:
            return None
        return pages[-1]

    def reserve_phone_call(self) -> bool:
        if self._phone_calls >= self._max_phone_calls:
            return False
        self._phone_calls += 1
        metrics.phone_calls_active.set(self._phone_calls)
        telemetry.record("phone_calls_active", self._phone_calls)
        return True

    def release_phone_call(self) -> None:
        self._phone_calls -= 1
        metrics.phone_calls_active.set(self._phone_calls)
        telemetry.record("phone_calls_active", self._phone_calls)

    @property
    def phone_lines_busy(self) -> bool:
        return self._phone_calls >= self._max_phone_calls

    async def disconnect(
        self, *, user_id: uuid.UUID | None = None, session_id: uuid.UUID | None = None
    ) -> None:
        """Close the pages of a user, or of one of their sign-in sessions."""
        for pages in list(self._pages.values()):
            for call in list(pages):
                if call.user_id is None:
                    continue
                if call.user_id == user_id or call.session_id == session_id:
                    await call.disconnect("signed_out")

    async def close_all(self) -> None:
        """The server is stopping."""
        pages = [call for calls in self._pages.values() for call in calls]
        await asyncio.gather(*(call.disconnect("shutdown") for call in pages))
