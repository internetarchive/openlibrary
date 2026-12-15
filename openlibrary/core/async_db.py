"""Async PostgreSQL access via Psycopg 3.

One pool per (event loop, logical database). An ``AsyncConnectionPool`` binds to
the loop that opens it, so FastAPI's loop, ``async_bridge``'s loop, and any other
caller (e.g. a pytest-asyncio loop) each get their own pool; a second logical
database gets its own pool again, with its own DSN.

Pools open lazily on first use, so bridged model methods work in the legacy
web.py process where no FastAPI lifespan runs. ``init_pool()`` pre-warms the
current loop's pool at FastAPI startup and ``close_pool()`` closes it at
shutdown. See ``docs/core/database.md`` for the full guide.

Most code reaches the main Open Library database through the module-level
helpers, which target ``MAIN``:

    await execute("INSERT ...", params)
    rows = await fetch_all("SELECT ...", params)
    row = await fetch_one("SELECT ...", params)
    count = await fetch_val("SELECT count(*) ...", params)

``fetch_all`` and ``fetch_one`` map rows through ``row_factory`` when one is
passed, e.g. ``class_row(Model)``, and return dict rows otherwise. Methods
that need several statements in one transaction use the connection directly:

    async with connection() as conn:
        await conn.execute(...)
        await conn.execute(...)

A second logical database (e.g. the BookWorm/v2 typed-patch tables) is reached
through a ``Database`` facade bound to a logical name, which routes to a
distinct DSN and a distinct pool:

    from openlibrary.core.async_db import bookworm_db
    await bookworm_db.execute("INSERT INTO patch ...", params)

The seam is config-driven: a name's DSN comes from its resolver in
``_DB_PARAMETERS`` (see ``register_database``). ``BOOKWORM`` defaults to the
main cluster with the database name overridden, so a same-cluster second DB
needs no config; moving it to a separate Postgres *instance* later is a DSN
setting, not a code change. There is deliberately no cross-database join or
foreign key — a v2 row references a Catalog record by key-string only.

Legacy sync code that has not been bridged yet keeps using the
``web.database`` handle in ``openlibrary/core/db.py``.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, AbstractContextManager, AsyncExitStack, asynccontextmanager, nullcontext, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Self, cast, overload

import web
from psycopg import AsyncCursor
from psycopg.rows import class_row, dict_row, tuple_row  # noqa: F401 class_row is re-exported for model modules
from psycopg_pool import AsyncConnectionPool

from openlibrary.utils import server_timing

logger = logging.getLogger("openlibrary.async_db")

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg.rows import BaseRowFactory

    Pool = AsyncConnectionPool[AsyncConnection[dict[str, Any]]]


# Logical database names. MAIN is the Open Library database the module-level
# helpers target; BOOKWORM is the second logical DB for v2/typed-patch tables.
MAIN = "main"
BOOKWORM = "bookworm"

# The Postgres database name for BOOKWORM when it defaults to the main cluster.
BOOKWORM_DB_NAME = "bookworm"


@dataclass
class _LoopPool:
    """One (loop, database)'s pool and the lock that serializes open and close."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    pool: Pool | None = None


# One entry per owning (loop, logical-database). Touched from multiple threads,
# so structural changes go through _entries_lock, never held across an await.
_entries: dict[tuple[asyncio.AbstractEventLoop, str], _LoopPool] = {}
_entries_lock = threading.Lock()
# Counter for pool names in logs.
_pool_names = itertools.count(1)


def _main_db_parameters() -> dict | None:
    """DSN for MAIN: web.py's configured ``db_parameters``."""
    return getattr(web.config, "db_parameters", None) or None


def _bookworm_db_parameters() -> dict | None:
    """DSN for BOOKWORM.

    Uses ``web.config.bookworm_db_parameters`` when set (how a future separate
    Postgres *instance* is pointed to — config only). Otherwise defaults to the
    main cluster with the database name overridden to ``bookworm``, so a
    same-cluster second DB needs no configuration.
    """
    if override := (getattr(web.config, "bookworm_db_parameters", None) or None):
        return override
    main = _main_db_parameters() or {}
    if not main.get("db"):
        return None
    return {**main, "db": BOOKWORM_DB_NAME}


# name -> resolver returning that database's web.py-shaped ``db_parameters``
# (or None when not configured). The seam: routing is by logical name, so the
# DSN behind a name can move without touching call sites.
_DB_PARAMETERS: dict[str, Callable[[], dict | None]] = {
    MAIN: _main_db_parameters,
    BOOKWORM: _bookworm_db_parameters,
}


def register_database(name: str, resolver: Callable[[], dict | None]) -> None:
    """Map a logical database name to a resolver returning its ``db_parameters``."""
    _DB_PARAMETERS[name] = resolver


# Set while connection() checks out a connection, so the pool's health-check
# query counts toward ``db-checkout`` instead of as a ``db`` query.
_checking_out: ContextVar[bool] = ContextVar("async_db_checking_out", default=False)


def _timed_query() -> AbstractContextManager[object]:
    return nullcontext() if _checking_out.get() else server_timing.timed("db")


class TimedCursor(AsyncCursor[Any]):
    """Times each query as ``db`` for Server-Timing, however it's run: the
    helpers below, ``conn.execute()``, or ``conn.cursor().execute()``.

    A plain cursor receives all its rows during ``execute()``, so the timing
    includes them. Named (server-side) cursors, ``stream()`` and ``copy()``
    aren't timed; nothing here uses them.
    """

    # Forwarded as-is: callers are typed against psycopg's own signatures, never this class.
    async def execute(self, *args: Any, **kwargs: Any) -> Self:
        with _timed_query():
            return await super().execute(*args, **kwargs)

    async def executemany(self, *args: Any, **kwargs: Any) -> None:
        with _timed_query():
            await super().executemany(*args, **kwargs)


def _connection_kwargs(db_parameters: dict) -> dict:
    """Translate web.py ``db_parameters`` into psycopg connection kwargs."""
    kwargs = {
        "dbname": db_parameters.get("db"),
        "user": db_parameters.get("user"),
        "password": db_parameters.get("pw") or "",
    }
    if host := db_parameters.get("host"):
        kwargs["host"] = host
    if port := db_parameters.get("port"):
        kwargs["port"] = port
    return kwargs


async def _open_pool(name: str) -> Pool | None:
    """Create and open a pool for ``name`` on the running loop.

    Returns None if that database is not configured. Closes the pool on failure
    or cancellation before re-raising.
    """
    resolver = _DB_PARAMETERS.get(name)
    db_parameters = (resolver() if resolver else None) or {}
    if not db_parameters.get("db"):
        logger.info("db_parameters not configured for %r; skipping async pool creation", name)
        return None

    pool = cast(
        "Pool",
        AsyncConnectionPool(
            kwargs={**_connection_kwargs(db_parameters), "row_factory": dict_row, "cursor_factory": TimedCursor},
            open=False,
            # Every worker has its own pool, and all of them share pgbouncer's 90 server
            # connections with web.py and Infobase (olsystem etc/pgbouncer/pgbouncer.ini).
            # At 20 per worker, a burst of Books API traffic took them all (#14124).
            min_size=1,
            max_size=2,
            # Re-check connections before checkout, so restarts and idle timeouts do not hand out dead ones.
            check=AsyncConnectionPool.check_connection,
            name=f"async-db-{name}-{next(_pool_names)}",
        ),
    )
    try:
        await pool.open(wait=True)
    except BaseException:
        # close() covers a pool that opened before the failure. Suppress
        # close-time errors so the original exception propagates.
        with suppress(Exception, asyncio.CancelledError):
            await pool.close()
        raise
    return pool


def _entry_for_loop(name: str) -> _LoopPool:
    """Return the running loop's entry for ``name``, creating it on first use."""
    key = (asyncio.get_running_loop(), name)
    with _entries_lock:
        entry = _entries.get(key)
        if entry is None:
            entry = _entries[key] = _LoopPool()
    return entry


async def _pool_for_loop(name: str = MAIN) -> Pool | None:
    """Return the running loop's pool for ``name``, creating it lazily if needed.

    The entry lock covers opens and closes, so a close waits out an in-flight
    open. A cancelled opener leaves the pool unset for the next caller to retry.
    """
    entry = _entry_for_loop(name)
    if entry.pool is not None:
        return entry.pool
    async with entry.lock:
        if entry.pool is None:
            entry.pool = await _open_pool(name)
        return entry.pool


def pool_stats(db: str = MAIN) -> dict[str, int] | None:
    """The running loop's pool statistics for ``db`` (``pool_size``, ``pool_available``, ``requests_waiting``, ...), or None without a pool."""
    with _entries_lock:
        entry = _entries.get((asyncio.get_running_loop(), db))
    if entry is None or entry.pool is None:
        return None
    return entry.pool.get_stats()


async def init_pool(db: str = MAIN) -> None:
    """Pre-warm the running loop's pool for ``db``. Reuses an existing pool."""
    await _pool_for_loop(db)


async def close_pool(db: str | None = None) -> None:
    """Close the running loop's pool for ``db``, or all of its pools if ``db`` is None.

    Other loops keep theirs. Waits out an in-flight open first. A failed close
    stays cached so a later call can retry.
    """
    loop = asyncio.get_running_loop()
    with _entries_lock:
        names = [name for (entry_loop, name) in _entries if entry_loop is loop and (db is None or name == db)]
    for name in names:
        await _close_one(loop, name)


async def _close_one(loop: asyncio.AbstractEventLoop, name: str) -> None:
    with _entries_lock:
        entry = _entries.get((loop, name))
    if entry is None:
        return
    async with entry.lock:
        pool = entry.pool
        if pool is None:
            return
        try:
            await pool.close()
        except Exception:
            logger.exception("Error closing async DB pool %r for the running event loop", name)
            return
        entry.pool = None


@asynccontextmanager
async def connection(db: str = MAIN) -> AsyncIterator[AsyncConnection[dict[str, Any]]]:
    """Check out a connection from the running loop's pool for ``db``.

    Commits on clean exit, rolls back on error. Raises RuntimeError if that
    database is not configured. The checkout is timed as ``db-checkout``: waiting
    for a free connection, plus the pool's health check on it.
    """
    pool = await _pool_for_loop(db)
    if pool is None:
        raise RuntimeError(f"No async database pool available for {db!r}; ensure its db_parameters are configured (or call init_pool() during app startup)")
    async with AsyncExitStack() as stack:
        token = _checking_out.set(True)
        try:
            with server_timing.timed("db-checkout"):
                conn = await stack.enter_async_context(pool.connection())
        finally:
            _checking_out.reset(token)
        yield conn


async def _run(
    conn: AsyncConnection[dict[str, Any]],
    query: str,
    params: dict[str, Any] | None,
    row_factory: BaseRowFactory[Any] | None,
) -> AsyncCursor[Any]:
    """Run ``query`` on ``conn`` and return the cursor. ``TimedCursor`` times it."""
    if row_factory is None:
        return await conn.execute(query, params)
    cursor = conn.cursor(row_factory=row_factory)
    await cursor.execute(query, params)
    return cursor


async def execute(query: str, params: dict[str, Any] | None = None, *, db: str = MAIN) -> None:
    """Run one statement on its own pooled connection."""
    async with connection(db) as conn:
        await _run(conn, query, params, None)


@overload
async def fetch_all(query: str, params: dict[str, Any] | None = None, *, db: str = MAIN) -> list[dict[str, Any]]: ...
@overload
async def fetch_all[T](query: str, params: dict[str, Any] | None = None, *, row_factory: BaseRowFactory[T], db: str = MAIN) -> list[T]: ...
async def fetch_all(
    query: str,
    params: dict[str, Any] | None = None,
    *,
    row_factory: BaseRowFactory[Any] | None = None,
    db: str = MAIN,
) -> list[Any]:
    """Every row of one query. Dict rows by default, ``row_factory`` maps them."""
    async with connection(db) as conn:
        cursor = await _run(conn, query, params, row_factory)
        return await cursor.fetchall()


@overload
async def fetch_one(query: str, params: dict[str, Any] | None = None, *, db: str = MAIN) -> dict[str, Any] | None: ...
@overload
async def fetch_one[T](query: str, params: dict[str, Any] | None = None, *, row_factory: BaseRowFactory[T], db: str = MAIN) -> T | None: ...
async def fetch_one(
    query: str,
    params: dict[str, Any] | None = None,
    *,
    row_factory: BaseRowFactory[Any] | None = None,
    db: str = MAIN,
) -> Any:
    """First row of one query, or None if it matched nothing."""
    async with connection(db) as conn:
        cursor = await _run(conn, query, params, row_factory)
        return await cursor.fetchone()


async def fetch_val(query: str, params: dict[str, Any] | None = None, *, db: str = MAIN) -> Any:
    """First column of the first row, or None if there were no rows."""
    row = await fetch_one(query, params, row_factory=tuple_row, db=db)
    return row[0] if row is not None else None


@dataclass(frozen=True)
class Database:
    """A facade bound to one logical database, routing to its own DSN and pool.

    Lets v2 call sites read as ``await bookworm_db.fetch_all(...)`` while the
    main database keeps the bare module-level helpers.
    """

    name: str

    def connection(self) -> AbstractAsyncContextManager[AsyncConnection[dict[str, Any]]]:
        return connection(self.name)

    async def execute(self, query: str, params: dict[str, Any] | None = None) -> None:
        await execute(query, params, db=self.name)

    async def fetch_all(self, query: str, params: dict[str, Any] | None = None, *, row_factory: BaseRowFactory[Any] | None = None) -> list[Any]:
        if row_factory is None:
            return await fetch_all(query, params, db=self.name)
        return await fetch_all(query, params, row_factory=row_factory, db=self.name)

    async def fetch_one(self, query: str, params: dict[str, Any] | None = None, *, row_factory: BaseRowFactory[Any] | None = None) -> Any:
        if row_factory is None:
            return await fetch_one(query, params, db=self.name)
        return await fetch_one(query, params, row_factory=row_factory, db=self.name)

    async def fetch_val(self, query: str, params: dict[str, Any] | None = None) -> Any:
        return await fetch_val(query, params, db=self.name)

    async def init_pool(self) -> None:
        await init_pool(self.name)

    def pool_stats(self) -> dict[str, int] | None:
        return pool_stats(self.name)


# The second logical database for the BookWorm/v2 typed-patch tables.
bookworm_db = Database(BOOKWORM)
