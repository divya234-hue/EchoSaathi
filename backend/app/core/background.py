"""Work that must finish even if the request that started it is cancelled."""

import asyncio
from collections.abc import Coroutine
from typing import Any


class Cleanup:
    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[Any]] = set()

    async def run(self, work: Coroutine[Any, Any, None]) -> None:
        """Wait for `work`. Cancelling the waiter does not cancel the work."""
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        await asyncio.shield(task)

    @property
    def count(self) -> int:
        """Work started and not yet finished."""
        return len(self._tasks)

    async def drain(self, timeout: float) -> None:
        """Called at shutdown, before the database closes."""
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=timeout)
