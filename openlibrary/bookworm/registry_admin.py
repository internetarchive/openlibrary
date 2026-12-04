"""What the /import/feeds admin page reads: ``feed_registry`` rows, and the
import batch each feed harvests into."""

from __future__ import annotations

import web

from openlibrary.bookworm.harvest import batch_name
from openlibrary.bookworm.registry import FeedRegistry
from openlibrary.core.async_db import fetch_all


async def list_feeds() -> list[FeedRegistry]:
    rows = await fetch_all("SELECT * FROM feed_registry ORDER BY id")
    return [FeedRegistry._from_row(row) for row in rows]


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
