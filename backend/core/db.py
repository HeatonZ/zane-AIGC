"""Lazy-loaded PostgreSQL async connection pool and bounded transaction helpers."""
from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any


class Database:
    """Manages an async PostgreSQL connection pool with bounded read/write transaction scopes.

    Importing this module never loads psycopg or opens sockets. Either pass a ``dsn``
    for real ``psycopg_pool.AsyncConnectionPool`` usage or inject an ``async_connect_factory``
    for isolated unit tests.
    """

    def __init__(
        self,
        dsn: str | None = None,
        *,
        min_size: int = 1,
        max_size: int = 10,
        lock_timeout_ms: int = 2000,
        statement_timeout_ms: int = 5000,
        transaction_timeout_ms: int = 10000,
        async_connect_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._dsn = dsn
        self._min_size = min_size
        self._max_size = max_size
        self._lock_timeout_ms = int(lock_timeout_ms)
        self._statement_timeout_ms = int(statement_timeout_ms)
        self._transaction_timeout_ms = int(transaction_timeout_ms)
        self._async_connect_factory = async_connect_factory
        self._pool: Any = None
    @property
    def min_size(self) -> int:
        return self._min_size

    @property
    def max_size(self) -> int:
        return self._max_size

    @property
    def is_configured(self) -> bool:
        return bool(self._dsn or self._async_connect_factory)

    @property
    def is_open(self) -> bool:
        return self._pool is not None

    async def open(self) -> None:
        if self._pool is not None or self._async_connect_factory is not None or not self._dsn:
            return
        import psycopg
        from psycopg_pool import AsyncConnectionPool

        if psycopg.__version__ != "3.3.10":
            raise RuntimeError(f"Expected pinned psycopg 3.3.10, got {psycopg.__version__}")
        options = (
            f"-c lock_timeout={self._lock_timeout_ms}ms "
            f"-c statement_timeout={self._statement_timeout_ms}ms "
            f"-c transaction_timeout={self._transaction_timeout_ms}ms"
        )
        pool = AsyncConnectionPool(
            conninfo=self._dsn,
            min_size=self._min_size,
            max_size=self._max_size,
            open=False,
            kwargs={"autocommit": False, "connect_timeout": 5, "options": options},
        )
        await pool.open(wait=True)
        self._pool = pool

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    @asynccontextmanager
    async def _connection(self) -> AsyncIterator[Any]:
        if self._async_connect_factory is not None:
            conn = await self._async_connect_factory()
            try:
                yield conn
            finally:
                await conn.close()
            return
        if self._pool is None:
            raise RuntimeError("Database pool is not open")
        async with self._pool.connection() as conn:
            yield conn
    @asynccontextmanager
    async def read_only_tx(self) -> AsyncIterator[Any]:
        """Acquire a connection, start a READ ONLY transaction, and yield an async cursor."""
        apply_local_timeouts = self._pool is None
        async with self._connection() as conn:
            async with conn.transaction():
                async with conn.cursor() as cur:
                    await cur.execute("SET TRANSACTION READ ONLY")
                    if apply_local_timeouts:
                        await cur.execute(f"SET LOCAL statement_timeout = '{self._statement_timeout_ms}ms'")
                    yield cur

    @asynccontextmanager
    async def write_tx(self) -> AsyncIterator[Any]:
        """Acquire a connection, start READ COMMITTED with bounded lock/statement/tx timeouts."""
        apply_local_timeouts = self._pool is None
        async with self._connection() as conn:
            async with conn.transaction():
                async with conn.cursor() as cur:
                    if apply_local_timeouts:
                        await cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                        await cur.execute(f"SET LOCAL lock_timeout = '{self._lock_timeout_ms}ms'")
                        await cur.execute(f"SET LOCAL statement_timeout = '{self._statement_timeout_ms}ms'")
                        await cur.execute(f"SET LOCAL transaction_timeout = '{self._transaction_timeout_ms}ms'")
                    yield cur
