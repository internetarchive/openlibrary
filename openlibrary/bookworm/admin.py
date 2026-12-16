"""Read/write helpers backing the BookWorm feed-registry admin UI (#14977).

Everything here is new DB work, so it goes through the async psycopg3 pool
(``openlibrary.core.async_db``) rather than the legacy sync ``db`` the rest of
:mod:`openlibrary.bookworm.registry` still uses (CLAUDE.md: no new sync queries).

Two kinds of helper:

- :func:`feed_run_stats` — a read-only per-feed run summary, joining
  ``import_item`` to ``import_batch`` on the stable ``{provider}-opds`` batch
  name (see :func:`openlibrary.bookworm.harvest.batch_name`). This is the
  "what did this feed stage/create/fail, and when" view the monitor page shows.
- :func:`set_feed_url` / :func:`set_feed_cursor` — the two mutation primitives
  the registry model has no method for. Editing a URL moves the row *in place*
  rather than registering a second one (the stale-row gotcha), and clearing the
  cursor sets ``last_updated`` back to NULL so the feed re-harvests from scratch.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from openlibrary.bookworm.harvest import batch_name
from openlibrary.bookworm.registry import FORCE_FULL_REIMPORT, FeedRegistry
from openlibrary.core import async_db


class FeedUrlConflict(Exception):
    """Another feed row already holds the target ``(provider_name, url)``.

    ``feed_registry`` is ``UNIQUE (provider_name, url)``. Moving a row onto a URL
    a sibling row already occupies would violate that constraint, so we refuse
    loudly and name the conflicting row rather than letting Postgres raise an
    opaque integrity error.
    """

    def __init__(self, existing_id: int) -> None:
        self.existing_id = existing_id
        super().__init__(f"a feed for this provider is already registered at that URL (#{existing_id})")


@dataclass(frozen=True)
class FeedRunStats:
    """Per-feed harvest outcome, summarised from ``import_item`` rows.

    Keyed by :func:`openlibrary.bookworm.harvest.batch_name`. ``by_status`` maps
    each ``import_item.status`` (``pending``/``staged``/``created``/``modified``/
    ``found``/``failed`` ...) to a row count. ``last_harvest`` is the most recent
    ``import_time`` seen for the batch (NULL for rows not yet processed), and
    ``last_error`` is the ``error`` of the most recently failed row, or None.
    """

    by_status: dict[str, int] = field(default_factory=dict)
    total: int = 0
    last_harvest: dt.datetime | None = None
    last_error: str | None = None
    batch_id: int | None = None

    @property
    def staged(self) -> int:
        # Rows waiting for ImportBot: the harvester writes them as 'pending'.
        return self.by_status.get("pending", 0) + self.by_status.get("staged", 0)

    @property
    def created(self) -> int:
        return self.by_status.get("created", 0) + self.by_status.get("modified", 0) + self.by_status.get("found", 0)

    @property
    def failed(self) -> int:
        return self.by_status.get("failed", 0)


async def feed_run_stats(batch_names: list[str]) -> dict[str, FeedRunStats]:
    """Summarise ``import_item`` rows for each named batch.

    ``batch_names`` are ``{provider}-opds`` strings; the caller maps each feed to
    its batch name through :func:`harvest.batch_name` so the naming authority
    stays in one place. Returns a dict keyed by batch name; a feed that has never
    staged a row is simply absent (the caller defaults it to empty stats).
    """
    if not batch_names:
        return {}

    rows = await async_db.fetch_all(
        """
        SELECT b.name AS batch_name,
               min(b.id) AS batch_id,
               i.status AS status,
               count(*) AS n,
               max(i.import_time) AS last_import_time
        FROM import_batch b
        JOIN import_item i ON i.batch_id = b.id
        WHERE b.name = ANY(%(names)s)
        GROUP BY b.name, i.status
        """,
        {"names": batch_names},
    )

    by_status: dict[str, dict[str, int]] = {}
    totals: dict[str, int] = {}
    last_harvest: dict[str, dt.datetime | None] = {}
    # The oldest batch of each name: the one harvesting writes to, so its page is
    # where the per-feed progress bar links. (In practice a {provider}-opds name
    # is unique, but import_batch.name is not constrained to be.)
    batch_id: dict[str, int] = {}
    for row in rows:
        name = row["batch_name"]
        by_status.setdefault(name, {})[row["status"] or "unknown"] = row["n"]
        totals[name] = totals.get(name, 0) + row["n"]
        batch_id[name] = min(batch_id.get(name, row["batch_id"]), row["batch_id"])
        if row["last_import_time"] is not None:
            current = last_harvest.get(name)
            if current is None or row["last_import_time"] > current:
                last_harvest[name] = row["last_import_time"]

    # Most recent error per batch, separately: the error text lives on individual
    # failed rows, not on an aggregate.
    error_rows = await async_db.fetch_all(
        """
        SELECT DISTINCT ON (b.name) b.name AS batch_name, i.error AS error
        FROM import_batch b
        JOIN import_item i ON i.batch_id = b.id
        WHERE b.name = ANY(%(names)s) AND i.status = 'failed' AND i.error IS NOT NULL
        ORDER BY b.name, i.import_time DESC NULLS LAST, i.id DESC
        """,
        {"names": batch_names},
    )
    last_error = {row["batch_name"]: row["error"] for row in error_rows}

    return {
        name: FeedRunStats(
            by_status=by_status.get(name, {}),
            total=totals.get(name, 0),
            last_harvest=last_harvest.get(name),
            last_error=last_error.get(name),
            batch_id=batch_id.get(name),
        )
        for name in by_status
    }


async def set_feed_url(feed_id: int, provider_name: str, url: str) -> None:
    """Move a feed row onto ``url`` in place, refusing a stale-row collision.

    ``FeedRegistry.register`` is keyed on ``(provider_name, url)``, so changing a
    feed's URL by re-registering would leave the old row live alongside the new
    one -- two feeds for one provider, both harvested, with independent cursors
    competing for the same batch. Updating the existing row's ``url`` avoids that
    and preserves the row's cursor and id.

    Raises :class:`FeedUrlConflict` if a *different* row already holds
    ``(provider_name, url)`` (the ``UNIQUE`` constraint would reject the update).
    The pre-check names the conflicting row in the common case; the UPDATE is
    still wrapped so a writer that grabbed the URL *between* the two statements
    (a TOCTOU race) surfaces the same ``FeedUrlConflict``, not an opaque 500.
    """
    clash = await _conflicting_feed_id(feed_id, provider_name, url)
    if clash is not None:
        raise FeedUrlConflict(clash)

    try:
        await async_db.execute(
            "UPDATE feed_registry SET url = %(u)s, updated = %(now)s WHERE id = %(id)s",
            {"u": url, "now": dt.datetime.now(dt.UTC).replace(tzinfo=None), "id": feed_id},
        )
    except UniqueViolation:
        # Lost the race: another writer took (provider_name, url) after the check.
        clash = await _conflicting_feed_id(feed_id, provider_name, url)
        raise FeedUrlConflict(clash if clash is not None else -1) from None


async def _conflicting_feed_id(feed_id: int, provider_name: str, url: str) -> int | None:
    """The id of another row already holding ``(provider_name, url)``, or None."""
    clash = await async_db.fetch_val(
        "SELECT id FROM feed_registry WHERE provider_name = %(p)s AND url = %(u)s AND id <> %(id)s",
        {"p": provider_name, "u": url, "id": feed_id},
    )
    return int(clash) if clash is not None else None


async def set_feed_cursor(feed_id: int, last_updated: dt.datetime | None) -> None:
    """Set a feed's processing cursor, or clear it (``None`` → re-harvest all).

    Advancing/reseeding to a date moves ``last_updated`` forward or back;
    clearing it to NULL makes the next run backfill from the beginning (the
    documented "re-harvest from scratch" recovery). Deliberately a bare column
    write: unlike the harvester's own cursor advance, an admin reseed is not
    tied to a successful fetch.
    """
    await async_db.execute(
        "UPDATE feed_registry SET last_updated = %(ts)s, updated = %(now)s WHERE id = %(id)s",
        {"ts": last_updated, "now": dt.datetime.now(dt.UTC).replace(tzinfo=None), "id": feed_id},
    )


async def reset_feed(feed: FeedRegistry) -> int:
    """Queue a full re-import of ``feed``; returns how many import items were cleared.

    Empties the feed's batch (kept, so its id and link survive) and rewinds the
    cursor, so the next harvest fetches the whole feed and re-stages every record.
    The :data:`~openlibrary.bookworm.registry.FORCE_FULL_REIMPORT` flag makes that
    harvest skip the unchanged-acquisitions gate, which would otherwise drop every
    record already in the catalog. One statement, so it applies all or nothing.
    """
    return await async_db.fetch_val(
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
