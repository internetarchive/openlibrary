"""What the /import/feeds admin page reads: ``feed_registry`` rows, and the
import batch each feed harvests into."""

from __future__ import annotations

import web
from psycopg.types.json import Jsonb

from openlibrary.bookworm.harvest import batch_name
from openlibrary.bookworm.registry import FORCE_FULL_REIMPORT, FeedRegistry
from openlibrary.core.async_db import fetch_all, fetch_one, fetch_val


async def list_feeds() -> list[FeedRegistry]:
    rows = await fetch_all("SELECT * FROM feed_registry ORDER BY id")
    return [FeedRegistry._from_row(row) for row in rows]


async def get_feed(feed_id: int) -> FeedRegistry | None:
    row = await fetch_one("SELECT * FROM feed_registry WHERE id = %(id)s", {"id": feed_id})
    return FeedRegistry._from_row(row) if row else None


async def find_batches(feeds: list[FeedRegistry]) -> dict[int, web.storage]:
    """Each feed's import batch, keyed by feed id, with its items counted by status.

    A feed has no batch until its first harvest, so not every feed is in the result.
    """
    names = {batch_name(feed): feed.id for feed in feeds}
    if not names:
        return {}
    rows = await fetch_all(
        "SELECT b.id AS batch_id, b.name, i.status, count(i.id) AS count"
        " FROM import_batch b LEFT JOIN import_item i ON i.batch_id = b.id"
        " WHERE b.name = ANY(%(names)s)"
        " GROUP BY b.id, b.name, i.status ORDER BY b.id",
        {"names": list(names)},
    )
    batches: dict[int, web.storage] = {}
    for row in rows:
        feed_id = names[row["name"]]
        # import_batch.name isn't unique; harvesting uses the oldest batch of that name.
        batch = batches.setdefault(feed_id, web.storage(batch_id=row["batch_id"], name=row["name"], status_counts={}))
        if row["batch_id"] == batch.batch_id and row["status"] is not None:
            batch.status_counts[row["status"]] = row["count"]
    return batches


async def reset_feed(feed: FeedRegistry) -> int:
    """Queue a full re-import of ``feed``; returns how many import items were cleared.

    Empties the feed's batch (kept, so its id and link survive) and rewinds the
    cursor, so the next harvest fetches the whole feed and re-stages every record.
    The flag makes that harvest skip the unchanged-acquisitions gate, which would
    otherwise drop every record already in the catalog. One statement, so it
    applies all or nothing.
    """
    return await fetch_val(
        "WITH batch AS ("
        "  SELECT id FROM import_batch WHERE name = %(batch_name)s ORDER BY id LIMIT 1"
        "), cleared AS ("
        "  DELETE FROM import_item WHERE batch_id IN (SELECT id FROM batch) RETURNING 1"
        ")"
        " UPDATE feed_registry SET last_updated = NULL, data = data || %(flag)s,"
        " updated = (current_timestamp at time zone 'utc')"
        " WHERE id = %(id)s RETURNING (SELECT count(*) FROM cleared)",
        {"batch_name": batch_name(feed), "flag": Jsonb({FORCE_FULL_REIMPORT: True}), "id": feed.id},
    )
