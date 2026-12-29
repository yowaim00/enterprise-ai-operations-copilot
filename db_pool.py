"""Thread-safe PostgreSQL connection pool built on psycopg_pool."""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg_pool import ConnectionPool

_pool_lock = threading.Lock()
_pool: ConnectionPool | None = None
_pool_key: tuple[str, str, str, str, str, int, int] | None = None


def _pool_config() -> tuple[tuple[str, str, str, str, str, int, int], int, int]:
    min_size = max(1, int(os.getenv("DB_POOL_MIN", "1")))
    max_size = max(min_size, int(os.getenv("DB_POOL_MAX", "10")))
    key = (
        os.getenv("PGHOST", ""),
        os.getenv("PGPORT", ""),
        os.getenv("PGDATABASE", ""),
        os.getenv("PGUSER", ""),
        os.getenv("PGPASSWORD", ""),
        min_size,
        max_size,
    )
    return key, min_size, max_size


def init_pool(connect_timeout: int = 5) -> ConnectionPool:
    """Return a lazily initialized ConnectionPool, recreating it if PG* env changes."""
    global _pool, _pool_key
    key, min_size, max_size = _pool_config()
    with _pool_lock:
        if _pool is not None and _pool_key == key and not _pool.closed:
            return _pool
        if _pool is not None and not _pool.closed:
            _pool.close()
        _pool = ConnectionPool(
            conninfo="",
            min_size=min_size,
            max_size=max_size,
            timeout=float(connect_timeout),
            kwargs={"connect_timeout": connect_timeout},
            open=True,
        )
        _pool_key = key
        return _pool


def close_pool() -> None:
    """Close the active connection pool (safe to call multiple times)."""
    global _pool, _pool_key
    with _pool_lock:
        if _pool is not None and not _pool.closed:
            _pool.close()
        _pool = None
        _pool_key = None


@contextmanager
def get_connection(
    *,
    row_factory=None,
    connect_timeout: int = 5,
) -> Iterator[psycopg.Connection]:
    """Borrow a pooled connection and restore its row_factory on return."""
    pool = init_pool(connect_timeout=connect_timeout)
    with pool.connection(timeout=float(connect_timeout)) as connection:
        previous_factory = connection.row_factory
        if row_factory is not None:
            connection.row_factory = row_factory
        try:
            yield connection
        finally:
            if row_factory is not None:
                connection.row_factory = previous_factory
