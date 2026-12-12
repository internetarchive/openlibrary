"""The import queue: pending ``import_item`` rows, as ImportBot (``scripts/import_worker.py``) takes them.

A worker claims one pending row with ``SELECT ... FOR UPDATE SKIP LOCKED`` and keeps that transaction open while it
imports the row, so the row lock is the claim:

- Concurrent workers, in one process or many, never take the same row.
- If a worker dies, Postgres rolls back its transaction when the connection drops, and the row is pending again.
- Pausing a batch (moving its rows out of ``pending``) waits for the rows being imported, then they're skipped.

The import API reads ``import_item`` while a worker holds a row, which plain SELECTs can always do. It must never
update a pending row: it would wait on the worker that's waiting on it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from openlibrary.core import async_db

if TYPE_CHECKING:
    from psycopg import AsyncConnection

# Longer than any import takes, so it only ends a claim whose worker hung without its connection dropping.
CLAIM_IDLE_TIMEOUT_SECONDS = 600


@dataclass(frozen=True)
class QueuedItem:
    id: int
    batch_id: int | None
    ia_id: str | None
    data: str | None
    """The import record as JSON, or None to import the archive.org item ``ia_id``."""

    @property
    def label(self) -> str:
        """How logs name the item."""
        return self.ia_id or f"{self.batch_id}:{self.id}"


@dataclass(frozen=True)
class QueueStats:
    pending: int
    oldest_pending_seconds: float
    """How long the oldest pending row has waited, or 0 with none pending."""


class Claim:
    """A pending row this worker holds until the ``claim()`` block ends."""

    def __init__(self, conn: AsyncConnection[dict[str, Any]], item: QueuedItem):
        self._conn = conn
        self.item = item

    async def finish(self, status: str, *, error: str | None = None, ol_key: str | None = None) -> None:
        """Record the import's result; it's committed when the ``claim()`` block ends.

        The record is kept for a failed import, so it can be retried, and cleared otherwise.
        """
        await self._conn.execute(
            """
            UPDATE import_item
            SET status = %(status)s, error = %(error)s, ol_key = %(ol_key)s,
                import_time = clock_timestamp() AT TIME ZONE 'UTC',
                data = CASE WHEN %(keep_data)s THEN data END
            WHERE id = %(id)s
            """,
            {"status": status, "error": error, "ol_key": ol_key, "keep_data": status == "failed", "id": self.item.id},
        )

    async def release(self) -> None:
        """Give the row back unchanged, for this or another worker to try again."""
        await self._conn.rollback()


@asynccontextmanager
async def claim(skip: Collection[int] = ()) -> AsyncIterator[Claim | None]:
    """Hold the oldest pending row that no other worker holds, or yield None if there's none.

    The row stays pending, and locked, until the block ends: committed with the result ``Claim.finish()`` wrote,
    or given back if the block raised, or nothing was written.

    :param skip: ids of rows not to claim now, e.g. ones waiting to be retried
    """
    async with async_db.connection() as conn:
        await conn.execute("SELECT set_config('idle_in_transaction_session_timeout', %(ms)s, true)", {"ms": f"{CLAIM_IDLE_TIMEOUT_SECONDS * 1000}"})
        cursor = await conn.execute(
            """
            SELECT id, batch_id, ia_id, data FROM import_item
            WHERE status = 'pending' AND NOT id = ANY(%(skip)s::int[])
            ORDER BY id
            LIMIT 1
            FOR UPDATE SKIP LOCKED
            """,
            {"skip": list(skip)},
        )
        row = await cursor.fetchone()
        yield Claim(conn, QueuedItem(**row)) if row else None


async def pending_among(item_ids: Collection[int]) -> list[int]:
    """The rows among ``item_ids`` that are still pending."""
    rows = await async_db.fetch_all("SELECT id FROM import_item WHERE id = ANY(%(ids)s::int[]) AND status = 'pending'", {"ids": list(item_ids)})
    return [row["id"] for row in rows]


async def stats() -> QueueStats:
    row = await async_db.fetch_one(
        """
        SELECT count(*) AS pending,
               coalesce(extract(epoch FROM (now() AT TIME ZONE 'UTC') - min(added_time)), 0) AS oldest_pending_seconds
        FROM import_item
        WHERE status = 'pending'
        """
    )
    assert row is not None
    return QueueStats(pending=row["pending"], oldest_pending_seconds=max(float(row["oldest_pending_seconds"]), 0.0))
