"""How a page leaving is recorded: never as a server error, and always logged."""

import asyncio
from unittest.mock import patch

from app.core import metrics, telemetry
from app.core.telemetry import TelemetryStore
from tests.platform.base import AppTest

HANDLER_LOG = "app.websocket.handler"


def prometheus(method: str, route: str, status: str) -> float:
    return metrics.http_requests.labels(method, route, status)._value.get()


class DisconnectTest(AppTest):
    def setUp(self):
        super().setUp()
        self.store = TelemetryStore()
        patcher = patch.object(telemetry, "STORE", self.store)
        patcher.start()
        self.addCleanup(patcher.stop)

    def counts(self, name):
        return {dims: stats.count for dims, stats in self.store.summary(name, 60).items()}

    def ws_requests(self):
        return {b: n for (a, b), n in self.counts("http_requests").items() if a == "ws"}

    def disconnects(self, logs):
        return [r for r in logs.records if r.getMessage() == "ws.disconnected"]

    async def test_a_normal_close_is_a_101_and_is_logged(self):
        before = (prometheus("GET", "/ws", "101"), prometheus("GET", "/ws", "500"))
        ws = await self.open_page(await self.sign_up())
        with self.assertLogs(HANDLER_LOG, "INFO") as logs:
            await ws.close()
            await self.eventually(lambda: self.disconnects(logs) and self.ws_requests())

        self.assertEqual(self.disconnects(logs)[0].outcome, "normal")
        self.assertEqual(self.counts("ws_closes"), {("normal", ""): 1})
        self.assertEqual(self.ws_requests(), {"1xx": 1})
        self.assertEqual(prometheus("GET", "/ws", "101"), before[0] + 1)
        self.assertEqual(prometheus("GET", "/ws", "500"), before[1])

    async def test_an_abnormal_disconnect_is_not_a_server_error(self):
        before = prometheus("GET", "/ws", "500")
        ws = await self.open_page(await self.sign_up())
        with self.assertLogs(HANDLER_LOG, "INFO") as logs:
            ws._response.connection.transport.abort()  # the network drops
            await self.eventually(lambda: self.disconnects(logs) and self.ws_requests())

        self.assertEqual(self.disconnects(logs)[0].outcome, "abnormal")
        self.assertEqual(self.counts("ws_closes"), {("abnormal", ""): 1})
        self.assertEqual(self.ws_requests(), {"1xx": 1})
        self.assertEqual(prometheus("GET", "/ws", "500"), before)

    async def test_a_server_close_is_recorded_as_one(self):
        user = await self.sign_up()
        pages = [await self.open_page(user) for _ in range(3)]
        with self.assertLogs(HANDLER_LOG, "INFO") as logs:
            pages.append(await self.open_page(user))  # the oldest gives way
            self.assertEqual(await self.closed_with(pages[0]), 4409)
            await self.eventually(lambda: self.disconnects(logs) and self.ws_requests())

        self.assertEqual(self.disconnects(logs)[0].outcome, "server")
        self.assertEqual(self.counts("ws_closes"), {("server", ""): 1})
        self.assertEqual(self.ws_requests(), {"1xx": 1})

    async def test_a_genuine_failure_is_still_a_500(self):
        before = prometheus("POST", "/api/auth/login", "500")

        async def broken(*_):
            raise RuntimeError("internal detail")

        with (
            patch.object(self.context.accounts.auth, "login", broken),
            self.assertLogs("app.http", "ERROR"),
        ):
            response = await self.client.post(
                "/api/auth/login", json={"email": "a@example.com", "password": "x"}
            )
        self.assertEqual(response.status, 500)
        self.assertEqual(self.counts("http_requests").get(("api", "5xx")), 1)
        self.assertEqual(prometheus("POST", "/api/auth/login", "500"), before + 1)

    async def test_a_client_that_gives_up_before_an_answer_is_a_499(self):
        before = (
            prometheus("POST", "/api/auth/login", "499"),
            prometheus("POST", "/api/auth/login", "500"),
        )
        started = asyncio.Event()

        async def slow(*_):
            started.set()
            await asyncio.sleep(30)

        with patch.object(self.context.accounts.auth, "login", slow):
            request = asyncio.ensure_future(
                self.client.post(
                    "/api/auth/login", json={"email": "a@example.com", "password": "x"}
                )
            )
            await asyncio.wait_for(started.wait(), 5)
            request.cancel()
            await self.eventually(lambda: ("api", "4xx") in self.counts("http_requests"))

        self.assertEqual(self.counts("http_requests"), {("api", "4xx"): 1})
        self.assertEqual(prometheus("POST", "/api/auth/login", "499"), before[0] + 1)
        self.assertEqual(prometheus("POST", "/api/auth/login", "500"), before[1])
