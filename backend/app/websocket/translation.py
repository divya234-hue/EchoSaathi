"""One page's transcript translation: its preference, its cache and its pending work.

The page asks for it with `set_translation`; nothing is translated before. Each
result names the transcript it belongs to by `line_id`, a number that never
repeats on this page, so a late result cannot attach to another line. Work still
pending when the call ends, or moves on, is cancelled, and a result that arrives
afterwards is dropped: it is neither sent nor saved.

The original transcript is never changed. A translation is added next to it, and
kept in the saved conversation only if the user keeps history.
"""

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

from app.core.languages import base
from app.services.translation import Result, TranslationService

log = logging.getLogger(__name__)

CACHE_SIZE = 256

Send = Callable[[dict[str, Any]], Awaitable[None]]
Spawn = Callable[[Coroutine[Any, Any, Any]], "asyncio.Task[Any]"]


class LineTranslator:
    def __init__(self, service: TranslationService | None, send: Send, spawn: Spawn) -> None:
        self._service = service
        self._send = send
        self._spawn = spawn
        self.enabled = False
        self.target: str | None = None
        self._pending: set[asyncio.Task[Any]] = set()
        # Per page, never shared between users: (text, source, target) → translation.
        self._cache: OrderedDict[tuple[str, str, str], str] = OrderedDict()
        self._generation = 0  # bumped whenever pending work must not land

    @property
    def available(self) -> bool:
        return self._service is not None and self._service.available()

    def hello(self) -> dict[str, Any]:
        available = self.available
        languages = list(self._service.languages) if available and self._service else []
        return {
            "available": available,
            "enabled": self.enabled,
            "target": self.target,
            "languages": languages,
        }

    def state(self) -> dict[str, Any]:
        return {"type": "translation_state", "enabled": self.enabled, "target": self.target}

    async def configure(self, enabled: bool, target: str | None) -> None:
        """Apply the page's choice, checked here: the page is not trusted to know."""
        if not enabled:
            self.enabled = False
            self.cancel()
            await self._send(self.state())
            return
        service = self._service
        if service is None or not service.available():
            self.enabled = False
            await self._send(
                {
                    "type": "error",
                    "code": "translation_unavailable",
                    "message": "Translation is not available on this server.",
                }
            )
            await self._send(self.state())
            return
        chosen = service.target(target)
        if chosen is None:
            await self._send(
                {
                    "type": "error",
                    "code": "unsupported_language",
                    "message": "That language cannot be translated into.",
                }
            )
            await self._send(self.state())
            return
        if chosen != self.target:
            self.cancel()  # results for the old language would be in the wrong one
        self.enabled, self.target = True, chosen
        await self._send(self.state())

    def offer(self, line: dict[str, Any], line_id: int) -> None:
        """A transcript was sent: translate it in the background, if asked to."""
        service, target = self._service, self.target
        if not self.enabled or service is None or target is None:
            return
        text, source = str(line.get("text") or ""), line.get("lang")
        generation = self._generation
        reason = service.skip_reason(text, source, target)
        if reason is not None:
            self._spawn(
                self._deliver(line, line_id, service.skipped(reason, source, target), generation)
            )
            return
        key = (" ".join(text.split()).casefold(), base(source) or "", target)
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            result = Result("ok", base(source), target, text=cached, cached=True)
            self._spawn(self._deliver(line, line_id, result, generation))
            return
        if len(self._pending) >= service.per_call:
            self._spawn(
                self._deliver(line, line_id, service.skipped("busy", source, target), generation)
            )
            return
        task = self._spawn(self._translate(service, line, line_id, key))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def _translate(
        self,
        service: TranslationService,
        line: dict[str, Any],
        line_id: int,
        key: tuple[str, str, str],
    ) -> None:
        generation = self._generation
        result = await service.translate(str(line["text"]), line.get("lang"), key[2])
        if generation != self._generation:
            return  # the call ended or moved on while this was running
        if result.status == "ok" and result.text:
            self._cache[key] = result.text
            if len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)
        await self._deliver(line, line_id, result, generation)

    async def _deliver(
        self,
        line: dict[str, Any],
        line_id: int,
        result: Result,
        generation: int,
    ) -> None:
        if generation != self._generation:
            return
        if result.status == "ok" and result.text:
            # Next to the original, never instead of it. Saved only with history on.
            line["translation"] = result.text
            line["translation_lang"] = result.target
        await self._send(
            {
                "type": "translation",
                "line_id": line_id,
                "status": result.status,
                "text": result.text if result.status == "ok" else None,
                "source_lang": result.source,
                "target_lang": result.target,
                "cached": result.cached,
                "reason": result.reason,
            }
        )

    def cancel(self) -> None:
        """Drop all pending work: nothing started before this may land afterwards."""
        self._generation += 1
        for task in list(self._pending):
            task.cancel()
        self._pending.clear()

    def forget(self) -> None:
        """A new conversation: pending work and remembered translations both go."""
        self.cancel()
        self._cache.clear()
