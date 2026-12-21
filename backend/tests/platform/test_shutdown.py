"""Stopping fits inside the container's grace period, so the final metrics save runs.

Docker sends SIGTERM, waits `stop_grace_period` (compose.yaml), then kills. The
server spends at most CONNECTION_SHUTDOWN_S on open connections, CLEANUP_TIMEOUT_S
on background work and SHUTDOWN_SAVE_TIMEOUT_S on the last metrics save. These
tests check the sum, that `server.py` really passes the connection limit to aiohttp,
and, with the limits made small, that a stop with everything hanging takes no
longer than the sum. A real container stop is not covered here.
"""

import asyncio
import re
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from aiohttp import ClientSession, web

import server
from app import main
from app.context import CONTEXT
from app.services import metrics as history
from tests.platform.base import AppTest

COMPOSE = Path(__file__).resolve().parents[3] / "compose.yaml"
MARGIN_S = 3.0  # signal delivery, closing the database, process exit


def grace_period_s() -> float:
    match = re.search(r"^\s*stop_grace_period:\s*(\d+)s\s*$", COMPOSE.read_text("utf-8"), re.M)
    assert match, "compose.yaml has no stop_grace_period in seconds"
    return float(match.group(1))


class BudgetTest(unittest.TestCase):
    def test_the_worst_case_stop_fits_the_grace_period(self):
        worst = (
            main.CONNECTION_SHUTDOWN_S + main.CLEANUP_TIMEOUT_S + history.SHUTDOWN_SAVE_TIMEOUT_S
        )
        self.assertLessEqual(worst + MARGIN_S, grace_period_s())

    def test_the_server_passes_its_connection_limit_to_aiohttp(self):
        with (
            patch.object(server, "load_env"),  # never reads backend/.env
            patch.object(server.Settings, "from_env", return_value=MagicMock(auth_required=False)),
            patch.object(server, "configure_logging"),
            patch.object(main, "make_app", return_value=object()),
            patch.object(server.web, "run_app") as run_app,
        ):
            server.main([])
        self.assertEqual(run_app.call_args.kwargs["shutdown_timeout"], main.CONNECTION_SHUTDOWN_S)


class HungStopTest(AppTest):
    """A request, a background task and the database all hang while stopping."""

    LIMIT_S = 0.3

    async def asyncSetUp(self) -> None:
        for patcher in (
            patch.object(main, "CLEANUP_TIMEOUT_S", self.LIMIT_S),
            patch.object(history, "SHUTDOWN_SAVE_TIMEOUT_S", self.LIMIT_S),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.app = main.make_app(self.settings)
        self.started = asyncio.Event()

        async def hang(_request: web.Request) -> web.Response:
            self.started.set()
            await asyncio.sleep(3600)
            return web.Response()

        self.app.router.add_get("/hang", hang)
        self.runner = web.AppRunner(self.app, shutdown_timeout=self.LIMIT_S, handle_signals=False)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]

    async def asyncTearDown(self) -> None:
        pass  # the test stops the runner itself

    async def test_a_stop_with_everything_hanging_ends_within_the_sum(self):
        context = self.app[CONTEXT]

        async def forever(*_args: object) -> None:
            await asyncio.sleep(3600)

        # A call summary that never finishes.
        waiter = asyncio.create_task(context.cleanup.run(forever()))
        # A database that never answers.
        context.metrics.store.add("http_requests", "counter", "GET", "200", 1)
        write = patch.object(context.metrics, "_write", forever)
        write.start()
        self.addCleanup(write.stop)

        async with ClientSession() as session:
            request = asyncio.create_task(session.get(f"http://127.0.0.1:{self.port}/hang"))
            await asyncio.wait_for(self.started.wait(), 5)
            began = time.monotonic()
            with self.assertLogs("app.services.metrics", "ERROR") as logs:
                await self.runner.cleanup()
            took = time.monotonic() - began
            request.cancel()
            waiter.cancel()
            await asyncio.gather(request, waiter, return_exceptions=True)

        self.assertLess(took, 3 * self.LIMIT_S + 1.5)
        self.assertGreaterEqual(took, 2 * self.LIMIT_S)  # it did wait for the work
        failed = [r for r in logs.records if r.getMessage() == "metrics.shutdown_save_failed"]
        self.assertEqual(len(failed), 1)
        self.assertGreater(failed[0].unsaved_minutes, 0)  # the log says what was lost


if __name__ == "__main__":
    unittest.main()
