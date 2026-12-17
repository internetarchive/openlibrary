"""Readers also read: the works most often read or listed alongside a work.

A nightly rebuild scores how strongly works share readers in the reading log
and in lists, and keeps each work's best matches in the ``readers_also_read``
table, so the book page needs one indexed lookup.

Scoring is weighted Jaccard over contributors: readers, and lists, each of
which counts like a reader whose books are the list's works. The shelf sets a
reader's weight for a work, a low rating cuts it, and readers and lists with
many books count for less:

    overlap(a, b) = sum over shared contributors of damping * min(weight_a, weight_b)
    mass(a)       = sum over all contributors of damping * weight_a
    score(a, b)   = overlap / (mass(a) + mass(b) - overlap)

where damping is 1 / ln(1 + the number of works the reader logged or the list
holds). Reading-log overlap only counts when at least three readers share the
pair, so no recommendation rests on one or two people's reading logs. List
overlap only counts when lists by at least two people share the pair, and each
person counts once, through their smallest list that holds both works.

A list's works are its work seeds, the works of its edition seeds, and the
works its merged seeds now redirect to. Infobase indexes a seed that has a note
or series position as ``seeds.thing`` rather than ``seeds``, so both are read.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from itertools import batched
from math import ceil
from time import monotonic
from typing import TYPE_CHECKING, Any, ClassVar

from psycopg import errors

from openlibrary.core.async_db import connection, fetch_all
from openlibrary.core.bookshelves import Bookshelves

if TYPE_CHECKING:
    from psycopg import AsyncConnection, AsyncCursor

logger = logging.getLogger("openlibrary.readers_also_read")

RELATED_PER_WORK = 12
MIN_CO_READERS = 3
MIN_RELATED_TO_SHOW = 6


@dataclass(frozen=True, slots=True)
class RebuildConfig:
    """Tuning for a rebuild."""

    already_read_weight: float = 1.0
    currently_reading_weight: float = 0.8
    want_to_read_weight: float = 0.4
    low_rating: int = 2
    low_rating_weight: float = 0.5
    max_books_per_reader: int = 500
    min_co_readers: int = MIN_CO_READERS
    list_weight: float = 1.0
    max_books_per_list: int = 500
    min_list_owners: int = 2
    min_weighted_entries: float = 20.0
    related_per_work: int = RELATED_PER_WORK
    include_private_reading_logs: bool = False
    batch_size: int = 500
    max_runtime_minutes: float = 120.0

    def __post_init__(self) -> None:
        if self.min_co_readers < MIN_CO_READERS:
            raise ValueError(f"min_co_readers must be at least {MIN_CO_READERS}, so no pair rests on one or two readers")
        for name in ("related_per_work", "batch_size", "max_books_per_reader", "max_books_per_list", "min_list_owners", "max_runtime_minutes"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        for name in ("already_read_weight", "currently_reading_weight", "want_to_read_weight", "low_rating_weight", "list_weight"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} can't be negative")

    @property
    def shelf_weights(self) -> dict[int, float]:
        shelves = Bookshelves.PRESET_BOOKSHELVES
        return {
            shelves["Already Read"]: self.already_read_weight,
            shelves["Currently Reading"]: self.currently_reading_weight,
            shelves["Want to Read"]: self.want_to_read_weight,
        }


@dataclass(frozen=True, slots=True)
class RebuildSummary:
    """What a rebuild stored, and how many works it covers: those eligible, those
    with related works, and those with enough related works to show a carousel."""

    eligible_works: int
    works_with_related: int
    works_with_carousel: int
    rows: int


class RebuildTimeoutError(RuntimeError):
    """A rebuild ran past ``RebuildConfig.max_runtime_minutes`` and was rolled back."""

    def __init__(self, message: str = "The rebuild ran past max_runtime_minutes, so it was rolled back") -> None:
        super().__init__(message)


async def _execute_by(
    conn: AsyncConnection[dict[str, Any]],
    deadline: float,
    query: str,
    params: dict[str, Any] | None = None,
) -> AsyncCursor[dict[str, Any]]:
    """Run ``query`` with a statement timeout of the time left before ``deadline``, a ``monotonic()`` time.

    Raises RebuildTimeoutError once that time is up, whether before the statement starts or while it runs.
    """
    left = deadline - monotonic()
    if left <= 0:
        raise RebuildTimeoutError
    await conn.execute("SELECT set_config('statement_timeout', %(timeout)s, true)", {"timeout": str(ceil(left * 1000))})
    try:
        return await conn.execute(query, params)
    except errors.QueryCanceled as e:
        if monotonic() < deadline:
            raise
        raise RebuildTimeoutError from e


class ReadersAlsoRead:
    TABLENAME = "readers_also_read"

    _PUBLIC_READERS_ONLY: ClassVar[str] = (
        "WHERE bookshelves_books.username IN ("
        " SELECT substring(store.key FROM '^/people/(.+)/preferences$')"
        " FROM store JOIN store_index ON store_index.store_id = store.id"
        " WHERE store_index.type = 'preferences' AND store_index.name = 'public_readlog' AND store_index.value = 'yes')"
    )

    _READER_ENTRIES: ClassVar[str] = (
        "CREATE TEMP TABLE co_read_entries ON COMMIT DROP AS"
        " WITH shelved AS ("
        " SELECT bookshelves_books.username, bookshelves_books.work_id, max(shelf.weight) AS weight"
        " FROM bookshelves_books"
        " JOIN unnest(%(shelf_ids)s::int[], %(shelf_weights)s::float8[]) AS shelf (bookshelf_id, weight)"
        " ON shelf.bookshelf_id = bookshelves_books.bookshelf_id AND shelf.weight > 0"
        " {readers_filter}"
        " GROUP BY bookshelves_books.username, bookshelves_books.work_id),"
        " readers AS ("
        " SELECT username, 1 / ln(1 + count(*)::float8) AS damping FROM shelved"
        " GROUP BY username HAVING count(*) <= %(max_books_per_reader)s)"
        " SELECT shelved.username AS contributor, shelved.username AS owner, false AS from_list, shelved.work_id, readers.damping,"
        " shelved.weight * CASE WHEN ratings.rating <= %(low_rating)s THEN %(low_rating_weight)s ELSE 1 END AS weight"
        " FROM shelved JOIN readers ON readers.username = shelved.username"
        " LEFT JOIN ratings ON ratings.username = shelved.username AND ratings.work_id = shelved.work_id"
    )

    _LIST_ENTRIES: ClassVar[str] = (
        "INSERT INTO co_read_entries (contributor, owner, from_list, work_id, damping, weight)"
        " WITH seeds AS ("
        " SELECT list_thing.key AS list_key, seed.id AS seed_id, seed.key AS seed_key, seed.type AS seed_type"
        " FROM thing list_type"
        " JOIN property ON property.type = list_type.id AND property.name IN ('seeds', 'seeds.thing')"
        " JOIN datum_ref ON datum_ref.key_id = property.id"
        " JOIN thing list_thing ON list_thing.id = datum_ref.thing_id AND list_thing.type = list_type.id"
        " JOIN thing seed ON seed.id = datum_ref.value"
        " WHERE list_type.key = '/type/list'),"
        " listed AS ("
        " SELECT list_key, seed_key AS work_key FROM seeds WHERE seed_type = (SELECT id FROM thing WHERE key = '/type/work')"
        " UNION"
        " SELECT seeds.list_key, work_thing.key FROM seeds"
        " JOIN edition_ref ON edition_ref.thing_id = seeds.seed_id AND edition_ref.key_id = ("
        "SELECT property.id FROM property JOIN thing ON thing.id = property.type WHERE thing.key = '/type/edition' AND property.name = 'works')"
        " JOIN thing work_thing ON work_thing.id = edition_ref.value AND work_thing.type = (SELECT id FROM thing WHERE key = '/type/work')"
        " WHERE seeds.seed_type = (SELECT id FROM thing WHERE key = '/type/edition')"
        " UNION"
        " SELECT seeds.list_key, work_thing.key FROM seeds"
        " JOIN datum_str ON datum_str.thing_id = seeds.seed_id AND datum_str.key_id = ("
        "SELECT property.id FROM property JOIN thing ON thing.id = property.type WHERE thing.key = '/type/redirect' AND property.name = 'location')"
        " JOIN thing work_thing ON work_thing.key = datum_str.value AND work_thing.type = (SELECT id FROM thing WHERE key = '/type/work')"
        " WHERE seeds.seed_type = (SELECT id FROM thing WHERE key = '/type/redirect')),"
        " list_works AS ("
        " SELECT list_key, substring(work_key FROM '^/works/OL([0-9]+)W$')::int AS work_id FROM listed WHERE work_key ~ '^/works/OL[0-9]+W$'),"
        " lists AS ("
        " SELECT list_key, 1 / ln(1 + count(*)::float8) AS damping FROM list_works"
        " GROUP BY list_key HAVING count(*) <= %(max_books_per_list)s)"
        " SELECT list_works.list_key, coalesce(substring(list_works.list_key FROM '^/people/([^/]+)/lists/'), list_works.list_key),"
        " true, list_works.work_id, lists.damping, %(list_weight)s::float8"
        " FROM list_works JOIN lists ON lists.list_key = list_works.list_key"
    )

    _WORKS: ClassVar[tuple[str, ...]] = (
        (
            "CREATE TEMP TABLE co_read_works ON COMMIT DROP AS"
            " SELECT work_id, sum(weight) AS weighted_entries, sum(damping * weight) AS mass,"
            " count(*) FILTER (WHERE NOT from_list) AS readers, count(*) FILTER (WHERE from_list) AS list_owners"
            " FROM ("
            " SELECT work_id, from_list, damping, weight FROM co_read_entries WHERE NOT from_list"
            " UNION ALL"
            " SELECT work_id, true, max(damping), max(weight) FROM co_read_entries WHERE from_list GROUP BY work_id, owner"
            ") AS contributions"
            " GROUP BY work_id"
        ),
        "ALTER TABLE co_read_works ADD PRIMARY KEY (work_id)",
        "ANALYZE co_read_works",
    )

    _PAIRABLE: ClassVar[str] = (
        "CREATE TEMP TABLE co_read_pairable ON COMMIT DROP AS"
        " SELECT co_read_entries.* FROM co_read_entries JOIN co_read_works ON co_read_works.work_id = co_read_entries.work_id"
        " WHERE CASE WHEN co_read_entries.from_list THEN co_read_works.list_owners >= %(min_list_owners)s"
        " ELSE co_read_works.readers >= %(min_co_readers)s END"
    )

    _INDEX_PAIRABLE: ClassVar[tuple[str, ...]] = (
        "DROP TABLE co_read_entries",
        "CREATE INDEX ON co_read_pairable (contributor)",
        "CREATE INDEX ON co_read_pairable (work_id)",
        "ANALYZE co_read_pairable",
    )

    _ELIGIBLE_WORKS: ClassVar[str] = "SELECT work_id FROM co_read_works WHERE weighted_entries >= %(min_weighted_entries)s ORDER BY work_id"

    _SCORE_BATCH: ClassVar[str] = (
        f"INSERT INTO {TABLENAME} (work_id, related_work_id, score, rank)"
        " WITH reader_pairs AS ("
        " SELECT source.work_id, related.work_id AS related_work_id, sum(source.damping * least(source.weight, related.weight)) AS overlap"
        " FROM co_read_pairable source"
        " JOIN co_read_pairable related"
        " ON related.contributor = source.contributor AND related.from_list = source.from_list AND related.work_id <> source.work_id"
        " WHERE source.work_id = ANY(%(work_ids)s::int[]) AND NOT source.from_list"
        " GROUP BY source.work_id, related.work_id"
        " HAVING count(*) >= %(min_co_readers)s),"
        " list_pairs AS ("
        " SELECT work_id, related_work_id, sum(overlap) AS overlap FROM ("
        " SELECT source.work_id, related.work_id AS related_work_id, max(source.damping * least(source.weight, related.weight)) AS overlap"
        " FROM co_read_pairable source"
        " JOIN co_read_pairable related"
        " ON related.contributor = source.contributor AND related.from_list = source.from_list AND related.work_id <> source.work_id"
        " WHERE source.work_id = ANY(%(work_ids)s::int[]) AND source.from_list"
        " GROUP BY source.work_id, related.work_id, source.owner) AS per_owner"
        " GROUP BY work_id, related_work_id"
        " HAVING count(*) >= %(min_list_owners)s),"
        " pairs AS ("
        " SELECT coalesce(reader_pairs.work_id, list_pairs.work_id) AS work_id,"
        " coalesce(reader_pairs.related_work_id, list_pairs.related_work_id) AS related_work_id,"
        " coalesce(reader_pairs.overlap, 0) + coalesce(list_pairs.overlap, 0) AS overlap"
        " FROM reader_pairs FULL JOIN list_pairs"
        " ON list_pairs.work_id = reader_pairs.work_id AND list_pairs.related_work_id = reader_pairs.related_work_id),"
        " scored AS ("
        " SELECT pairs.work_id, pairs.related_work_id, pairs.overlap / (source.mass + related.mass - pairs.overlap) AS score"
        " FROM pairs"
        " JOIN co_read_works source ON source.work_id = pairs.work_id"
        " JOIN co_read_works related ON related.work_id = pairs.related_work_id),"
        " ranked AS ("
        " SELECT work_id, related_work_id, score,"
        " row_number() OVER (PARTITION BY work_id ORDER BY score DESC, related_work_id) AS rank"
        " FROM scored)"
        " SELECT work_id, related_work_id, score, rank FROM ranked WHERE rank <= %(related_per_work)s"
    )

    _SUMMARY: ClassVar[str] = (
        "SELECT count(*) AS works_with_related,"
        " count(*) FILTER (WHERE related >= %(min_to_show)s) AS works_with_carousel,"
        " coalesce(sum(related), 0)::bigint AS rows"
        f" FROM (SELECT count(*) AS related FROM {TABLENAME} GROUP BY work_id) AS per_work"
    )

    @classmethod
    async def get_related_work_ids(cls, work_id: int, limit: int = RELATED_PER_WORK) -> list[int]:
        """IDs of the works most read alongside ``work_id``, best match first."""
        query = f"SELECT related_work_id FROM {cls.TABLENAME} WHERE work_id = %(work_id)s ORDER BY rank LIMIT %(limit)s"
        rows = await fetch_all(query, {"work_id": work_id, "limit": limit})
        return [row["related_work_id"] for row in rows]

    @classmethod
    async def rebuild(cls, config: RebuildConfig | None = None, dry_run: bool = False) -> RebuildSummary | None:
        """Recompute every work's related works in one transaction.

        Readers keep seeing the previous rows until the new ones commit. With
        ``dry_run`` the transaction is rolled back once the summary is taken.
        Returns None, leaving the table alone, while another rebuild is running.
        Raises RebuildTimeoutError, also leaving the table alone, once the
        rebuild runs past ``config.max_runtime_minutes``.
        """
        config = config or RebuildConfig()
        started = monotonic()
        deadline = started + config.max_runtime_minutes * 60
        shelf_weights = config.shelf_weights
        readers_filter = "" if config.include_private_reading_logs else cls._PUBLIC_READERS_ONLY
        reader_params = {
            "shelf_ids": list(shelf_weights),
            "shelf_weights": list(shelf_weights.values()),
            "max_books_per_reader": config.max_books_per_reader,
            "low_rating": config.low_rating,
            "low_rating_weight": config.low_rating_weight,
        }
        list_params = {"max_books_per_list": config.max_books_per_list, "list_weight": config.list_weight}
        floors = {"min_co_readers": config.min_co_readers, "min_list_owners": config.min_list_owners}

        async with connection() as conn:
            cursor = await conn.execute("SELECT pg_try_advisory_xact_lock(hashtext(%(table)s)) AS locked", {"table": cls.TABLENAME})
            lock = await cursor.fetchone()
            if not (lock and lock["locked"]):
                logger.warning("Skipping the rebuild of %s: another rebuild is running", cls.TABLENAME)
                return None

            await _execute_by(conn, deadline, cls._READER_ENTRIES.format(readers_filter=readers_filter), reader_params)
            if config.list_weight > 0:
                await _execute_by(conn, deadline, cls._LIST_ENTRIES, list_params)
            for statement in cls._WORKS:
                await _execute_by(conn, deadline, statement)
            await _execute_by(conn, deadline, cls._PAIRABLE, floors)
            for statement in cls._INDEX_PAIRABLE:
                await _execute_by(conn, deadline, statement)
            cursor = await _execute_by(conn, deadline, cls._ELIGIBLE_WORKS, {"min_weighted_entries": config.min_weighted_entries})
            work_ids = [row["work_id"] for row in await cursor.fetchall()]
            batches = list(batched(work_ids, config.batch_size, strict=False))
            logger.info("Found %d works to score in %d batches after %.0fs", len(work_ids), len(batches), monotonic() - started)

            await _execute_by(conn, deadline, f"DELETE FROM {cls.TABLENAME}")
            score_params = {**floors, "related_per_work": config.related_per_work}
            for done, batch in enumerate(batches, start=1):
                await _execute_by(conn, deadline, cls._SCORE_BATCH, {**score_params, "work_ids": list(batch)})
                logger.info("Scored batch %d of %d", done, len(batches))

            cursor = await _execute_by(conn, deadline, cls._SUMMARY, {"min_to_show": MIN_RELATED_TO_SHOW})
            totals = await cursor.fetchone()
            if dry_run:
                await conn.rollback()

        assert totals is not None
        summary = RebuildSummary(
            eligible_works=len(work_ids),
            works_with_related=totals["works_with_related"],
            works_with_carousel=totals["works_with_carousel"],
            rows=totals["rows"],
        )
        logger.info("Finished the %s %s in %.0fs: %s", cls.TABLENAME, "dry run" if dry_run else "rebuild", monotonic() - started, summary)
        return summary
