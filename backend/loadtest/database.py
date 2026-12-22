"""The load test's own database: SQLite in a temporary folder, or PostgreSQL.

PostgreSQL needs LOADTEST_DATABASE_URL: a server and an account with CREATEDB.
A private database is created on it, migrated, and dropped afterwards, so the
database the URL names is never written to. The URL and its password never
appear in reports or output.

Database events, PostgreSQL only:
  slowdown  one connection holds an exclusive lock on `users` for N seconds:
            sign-ins and history saves wait behind it.
  outage    new connections to the private database are refused and existing
            ones are terminated for N seconds, then allowed again.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.engine import make_url

from app.core.config import normalise_database_url
from app.db.engine import Database, migrate
from app.db.models import Conversation

ENV = "LOADTEST_DATABASE_URL"


class DatabaseUnavailable(RuntimeError):
    pass


class LoadDatabase:
    def __init__(self, kind: str) -> None:
        if kind not in ("sqlite", "postgres"):
            raise ValueError(f"unknown database kind: {kind}")
        self.kind = kind
        self.url = ""  # carries the password: never report it
        self.version: str | None = None
        self._folder: str | None = None
        self._server: Any = None
        self._name: str | None = None

    def describe(self) -> dict[str, Any]:
        """What a report may say about this database."""
        return {"kind": self.kind, "version": self.version}

    async def create(self) -> str:
        if self.kind == "sqlite":
            self._folder = tempfile.mkdtemp(prefix="echosaathi-load-")
            self.url = normalise_database_url(f"sqlite:///{Path(self._folder).as_posix()}/load.db")
            import sqlite3

            self.version = f"SQLite {sqlite3.sqlite_version}"
        else:
            server = os.environ.get(ENV, "")
            if not server:
                raise DatabaseUnavailable(f"{ENV} is not set: no PostgreSQL server to use")
            self._server = make_url(normalise_database_url(server))
            self._name = f"loadtest_{os.getpid()}_{uuid.uuid4().hex[:8]}"
            await self._admin(f'CREATE DATABASE "{self._name}"')
            self.url = self._server.set(database=self._name).render_as_string(hide_password=False)
            self.version = await self._admin("SHOW server_version", fetch=True)
            self.version = f"PostgreSQL {self.version}"
        await asyncio.to_thread(migrate, self.url)
        return self.url

    async def _connect(self, database: str | None = None) -> Any:
        import asyncpg  # only needed for PostgreSQL

        url = self._server
        return await asyncpg.connect(
            user=url.username,
            password=url.password,
            host=url.host,
            port=url.port or 5432,
            database=database or url.database,
            timeout=10,
        )

    async def _admin(self, statement: str, fetch: bool = False) -> Any:
        """One statement on the server's own database, outside a transaction."""
        connection = await self._connect()
        try:
            if fetch:
                return await connection.fetchval(statement)
            return await connection.execute(statement)
        finally:
            await connection.close()

    def _require_postgres(self) -> None:
        if self.kind != "postgres" or self._name is None:
            raise DatabaseUnavailable("database events need PostgreSQL")

    async def slowdown(self, seconds: float) -> dict[str, Any]:
        """Hold an exclusive lock on `users` for `seconds`."""
        self._require_postgres()
        connection = await self._connect(self._name)
        try:
            transaction = connection.transaction()
            await transaction.start()
            await connection.execute("LOCK TABLE users IN ACCESS EXCLUSIVE MODE")
            await asyncio.sleep(seconds)
            await transaction.rollback()
        finally:
            await connection.close()
        return {"kind": "slowdown", "seconds": seconds}

    async def outage(self, seconds: float) -> dict[str, Any]:
        """Refuse and terminate connections to the private database for `seconds`."""
        self._require_postgres()
        name = self._name
        await self._admin(f'ALTER DATABASE "{name}" WITH ALLOW_CONNECTIONS false')
        try:
            connection = await self._connect()
            try:
                terminated = await connection.fetchval(
                    "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
                    "WHERE datname = $1 AND pid <> pg_backend_pid()",
                    name,
                )
            finally:
                await connection.close()
            await asyncio.sleep(seconds)
        finally:
            await self._admin(f'ALTER DATABASE "{name}" WITH ALLOW_CONNECTIONS true')
        return {"kind": "outage", "seconds": seconds, "connections_terminated": terminated}

    async def conversations(self) -> int:
        database = Database(self.url)
        try:
            async with database.session() as db:
                return int(await db.scalar(select(func.count()).select_from(Conversation)) or 0)
        finally:
            await database.close()

    async def drop(self) -> None:
        if self.kind == "sqlite":
            if self._folder:
                shutil.rmtree(self._folder, ignore_errors=True)
            return
        if self._name is not None:
            await self._admin(f'DROP DATABASE IF EXISTS "{self._name}" WITH (FORCE)')
            self._name = None
