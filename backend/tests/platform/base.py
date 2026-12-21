"""A running app with a real database and fake speech providers."""

import asyncio
import atexit
import os
import shutil
import tempfile
import unittest
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy import delete
from sqlalchemy.engine import make_url

import exotel
import llm
import tts
from app.context import CONTEXT, Context
from app.core.config import Settings, normalise_database_url
from app.db.engine import Database, migrate
from app.db.models import Base, Role
from app.main import make_app
from app.websocket import call as calls

PASSWORD = "correct horse battery"
CSRF = {"X-Requested-With": "echosaathi"}
CARRIER_TOKEN = "test-carrier-token"
POSTGRES = os.environ.get("TEST_DATABASE_URL", "")
_template: Path | None = None
_postgres: str | None = None


def private_database_name() -> str:
    return f"echosaathi_test_{os.getpid()}_{uuid.uuid4().hex[:8]}"


def private_database_url(server_url: str, name: str) -> str:
    """The same PostgreSQL server and credentials, another database."""
    url = make_url(normalise_database_url(server_url))
    return url.set(database=name).render_as_string(hide_password=False)


def _on_server(statement: str, server_url: str) -> None:
    """One statement outside a transaction, as CREATE and DROP DATABASE need."""
    import asyncpg  # only needed with TEST_DATABASE_URL

    url = make_url(server_url)

    async def run() -> None:
        connection = await asyncpg.connect(
            user=url.username,
            password=url.password,
            host=url.host,
            port=url.port or 5432,
            database=url.database,
        )
        try:
            await connection.execute(statement)
        finally:
            await connection.close()

    asyncio.run(run())


def _postgres_database() -> str:
    """A database of this run's own on the TEST_DATABASE_URL server, dropped at exit.

    The database the URL names is never written to, so pointing it at a shared
    server cannot delete anyone's data. Needs the CREATEDB privilege.
    """
    global _postgres
    if _postgres is None:
        name = private_database_name()
        _on_server(f'CREATE DATABASE "{name}"', POSTGRES)
        atexit.register(_on_server, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)', POSTGRES)
        _postgres = private_database_url(POSTGRES, name)
        migrate(_postgres)
    return _postgres


async def empty_tables(database: Database) -> None:
    """Every table emptied, children first: what one test leaves, the next cannot see.

    Only ever run against a database the tests created themselves.
    """
    async with database.session() as db:
        for table in reversed(Base.metadata.sorted_tables):
            await db.execute(delete(table))


def database_url(folder: str) -> str:
    """A migrated database of the tests' own. SQLite: built once, then copied per test.
    PostgreSQL: one per run, emptied before each test."""
    global _template
    if POSTGRES:
        return _postgres_database()
    if _template is None:
        _template = Path(tempfile.mkdtemp()) / "template.db"
        migrate(f"sqlite+aiosqlite:///{_template.as_posix()}")
    target = Path(folder) / "test.db"
    shutil.copy(_template, target)
    return f"sqlite+aiosqlite:///{target.as_posix()}"


class FakeMic:
    """Stands in for both microphones."""

    instances: list["FakeMic"] = []

    def __init__(self, on_text: Any, **kwargs: Any) -> None:
        self.on_text, self.on_state = on_text, kwargs.get("on_state")
        self.kwargs = kwargs
        self.muted = self.started = self.stopped = False
        self.ready = True
        self.received = b""
        FakeMic.instances.append(self)

    def available(self) -> bool:
        return True

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def wait_ready(self, timeout: float) -> bool:
        return self.ready

    async def feed(self, data: bytes) -> None:
        self.received += data


class AppTest(unittest.IsolatedAsyncioTestCase):
    overrides: dict[str, Any] = {}

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        FakeMic.instances = []
        self.spoken: list[str] = []

        async def stream_pcm(text: str, emit: Any, **_: Any) -> tuple[int, bool]:
            self.spoken.append(text)
            await emit(b"\x02\x00" * 1600)
            return 40, False

        for patcher in (
            patch.object(calls, "MicSession", FakeMic),
            patch.object(calls, "BrowserMic", FakeMic),
            patch.object(exotel, "BrowserMic", FakeMic),
            patch.object(llm, "available", return_value=False),
            patch.object(tts, "stream_pcm", stream_pcm),
            patch.object(tts, "is_cached", return_value=True),
            patch.object(exotel, "hangup_request", return_value=None),
            patch.dict(os.environ, {"EXOTEL_WS_TOKEN": CARRIER_TOKEN}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.settings = Settings(
            jwt_secret="t" * 32, database_url=database_url(folder.name), **self.overrides
        )

    async def asyncSetUp(self) -> None:
        self.app = make_app(self.settings)
        self.context: Context = self.app[CONTEXT]
        accounts = self.context.accounts
        if POSTGRES and accounts:  # one database for the whole run (SQLite: a fresh copy)
            await empty_tables(accounts.database)
        self.server = TestServer(self.app)
        self.clients: list[TestClient] = []
        self.client = await self.new_client()

    async def asyncTearDown(self) -> None:
        for client in self.clients:
            await client.close()  # also stops the server they share

    async def new_client(self) -> TestClient:
        """Another browser: its own cookies, the same server."""
        client = TestClient(self.server)
        if not self.server.started:
            await client.start_server()
        self.clients.append(client)
        return client

    # --- people ------------------------------------------------------------

    async def sign_up(
        self, email: str = "asha@example.com", role: Role = Role.USER, client: Any = None
    ) -> dict[str, Any]:
        response = await (client or self.client).post(
            "/api/auth/register", json={"email": email, "password": PASSWORD}
        )
        self.assertEqual(response.status, 201, await response.text())
        body = await response.json()
        if role is not Role.USER:
            await self.context.require_accounts().admin.set_role(email, role)
        return {
            "id": body["user"]["id"],
            "token": body["access_token"],
            "headers": {"Authorization": f"Bearer {body['access_token']}"},
        }

    async def open_page(self, user: dict[str, Any], mode: str = "talk") -> Any:
        ws = await self.client.ws_connect(f"/ws?mode={mode}", headers=user["headers"])
        hello = await ws.receive_json(timeout=5)
        self.assertEqual(hello["type"], "hello")
        ws.hello = hello
        return ws

    async def until(self, ws: Any, kind: str) -> dict[str, Any]:
        """Skip messages until one of this type arrives."""
        async with asyncio.timeout(5):
            while True:
                message = await ws.receive_json()
                if message["type"] == kind:
                    return message

    async def closed_with(self, ws: Any) -> int | None:
        async with asyncio.timeout(5):
            while not ws.closed:
                await ws.receive()
        return ws.close_code

    async def eventually(self, condition: Any) -> None:
        async with asyncio.timeout(5):
            while not condition():
                await asyncio.sleep(0.01)
