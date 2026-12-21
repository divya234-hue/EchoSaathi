"""What only a real PostgreSQL server can show: asyncpg cancelling a query that
timed out, the pool replacing connections the server dropped, and a metrics save
blocked by a lock timing out and then succeeding without counting twice.

Skipped unless TEST_DATABASE_URL names a PostgreSQL server (see docs/TESTING.md).
"""

import asyncio
import time
import unittest
from unittest.mock import patch

from sqlalchemy import text

from app.core.telemetry import record
from app.services import metrics as history_module
from tests.platform.base import POSTGRES
from tests.platform.test_metrics_history import HistoryTest


@unittest.skipUnless(POSTGRES, "needs TEST_DATABASE_URL")
class PostgresTest(HistoryTest):
    async def scalar(self, sql: str, **params):
        async with self.database.engine.connect() as connection:
            return (await connection.execute(text(sql), params)).scalar()

    async def sleeping_queries(self) -> int:
        return await self.scalar(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE query LIKE 'SELECT pg_sleep(%' AND state = 'active' AND pid <> pg_backend_pid()"
        )

    async def test_a_timed_out_query_is_cancelled_on_the_server(self):
        began = time.monotonic()
        with self.assertRaises(TimeoutError):
            async with asyncio.timeout(0.5), self.database.engine.connect() as connection:
                await connection.execute(text("SELECT pg_sleep(30)"))
        self.assertLess(time.monotonic() - began, 5)
        # The server stops the query too, rather than sleeping on for 30 seconds.
        for _ in range(50):
            if await self.sleeping_queries() == 0:
                break
            await asyncio.sleep(0.1)
        self.assertEqual(await self.sleeping_queries(), 0)
        # And the pool still works.
        self.assertEqual(await self.scalar("SELECT 1"), 1)
        await self.database.ping()

    async def test_the_pool_recovers_after_the_server_drops_its_connections(self):
        # Fill the pool with a few idle connections.
        async def hold():
            async with self.database.engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
                await asyncio.sleep(0.2)

        await asyncio.gather(*(hold() for _ in range(3)))
        database = await self.scalar("SELECT current_database()")
        killed = await self.scalar(
            "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
            "WHERE datname = :name AND pid <> pg_backend_pid()",
            name=database,
        )
        self.assertGreaterEqual(killed, 1)
        # pool_pre_ping replaces the dead connections: no error reaches the caller.
        for _ in range(5):
            await self.database.ping()
        self.assertEqual(await self.database.schema_revision(), "0003")

    async def test_a_save_blocked_by_a_lock_times_out_then_saves_once(self):
        record("reply_wait", 120)
        self.clock.advance(5)
        cutoff = self.store.minute_now() - history_module.GRACE_MINUTES
        locker = await self.database.engine.connect()
        transaction = await locker.begin()
        try:
            await locker.execute(text("LOCK TABLE metric_minutes IN ACCESS EXCLUSIVE MODE"))
            with patch.object(history_module, "SAVE_CHUNK_TIMEOUT_S", 1):
                began = time.monotonic()
                with self.assertRaises(TimeoutError):
                    await self.history.save(cutoff)
                self.assertLess(time.monotonic() - began, 5)
            self.assertGreater(self.store.unsaved_count(), 0)  # kept for the retry
        finally:
            await transaction.rollback()
            await locker.close()
        self.assertGreaterEqual(await self.history.save(cutoff), 1)
        self.assertEqual(self.store.unsaved_count(), 0)
        self.assertEqual(await self.history.save(cutoff), 0)  # nothing left, nothing twice
        self.assertEqual(await self.total("reply_wait"), 1)


if __name__ == "__main__":
    unittest.main()
