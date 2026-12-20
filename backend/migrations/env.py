"""Alembic environment. The URL comes from DATABASE_URL unless the caller passes one."""

import asyncio
import os

from alembic import context
from sqlalchemy import Connection, pool
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import DEFAULT_SQLITE_URL, normalise_database_url
from app.core.env import load_env
from app.db.models import Base, UTCDateTime


def database_url() -> str:
    if url := context.config.attributes.get("database_url"):
        return str(url)
    load_env()
    return normalise_database_url(os.environ.get("DATABASE_URL") or DEFAULT_SQLITE_URL)


def render_item(kind: str, item: object, _context: object) -> str | bool:
    """Write the plain column type, so old migrations never depend on app code."""
    if kind == "type" and isinstance(item, UTCDateTime):
        return "sa.DateTime(timezone=True)"
    return False


def run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        compare_type=True,
        render_item=render_item,
        render_as_batch=connection.dialect.name == "sqlite",
    )
    with context.begin_transaction():
        context.run_migrations()


async def main() -> None:
    engine = create_async_engine(database_url(), poolclass=pool.NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(run)
    await engine.dispose()


asyncio.run(main())
