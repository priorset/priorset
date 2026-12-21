"""Database access: the schema and one shared connection pool."""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.resources import files

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

DEFAULT_URL = "postgresql://ps:ps@localhost:5433/ps"

# What a person sees when the database can't be reached.
UNAVAILABLE = "Priorset can't reach its database. Restart Priorset (docker restart priorset) and try again."
_MIGRATION_LOCK = 7_123_001  # any fixed number; stops two processes creating tables at once

_pool: AsyncConnectionPool | None = None
_pool_lock = asyncio.Lock()


def database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_URL)


def migrate(url: str | None = None) -> None:
    """Create the tables if they don't exist yet. Safe to run on every start."""
    sql = files("priorset").joinpath("schema.sql").read_text()
    with psycopg.connect(url or database_url(), autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (_MIGRATION_LOCK,))
        try:
            conn.execute(sql)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (_MIGRATION_LOCK,))


async def _get_pool() -> AsyncConnectionPool:
    global _pool
    async with _pool_lock:
        if _pool is None:
            # A request waits at most 5 s for a connection, so an agent hears quickly when the database is down.
            pool = AsyncConnectionPool(
                database_url(), min_size=1, max_size=5, timeout=5, open=False, kwargs={"row_factory": dict_row}
            )
            await pool.open()
            _pool = pool
    return _pool


@asynccontextmanager
async def connection() -> AsyncIterator[psycopg.AsyncConnection]:
    """A pooled connection. Its transaction commits on success and rolls back on error."""
    pool = await _get_pool()
    async with pool.connection() as conn:
        yield conn
