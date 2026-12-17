"""Tests for the "Readers also read" model and its nightly rebuild.

Unit tests patch the ``async_db`` helpers. Integration tests seed reading logs
and lists in real postgres and check the stored scores against hand-computed values.
"""

import math
from itertools import chain, repeat
from time import monotonic
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from psycopg import errors

from openlibrary.core import async_db
from openlibrary.core.bookshelves import Bookshelves
from openlibrary.core.readers_also_read import ReadersAlsoRead, RebuildConfig, RebuildSummary, RebuildTimeoutError, _execute_by

WANT_TO_READ = Bookshelves.PRESET_BOOKSHELVES["Want to Read"]
CURRENTLY_READING = Bookshelves.PRESET_BOOKSHELVES["Currently Reading"]
ALREADY_READ = Bookshelves.PRESET_BOOKSHELVES["Already Read"]
STOPPED_READING = Bookshelves.PRESET_BOOKSHELVES["Stopped Reading"]

A, B, C, D, E = 1, 2, 3, 4, 5

WORK_TYPE, EDITION_TYPE, LIST_TYPE, REDIRECT_TYPE, DELETE_TYPE = "/type/work", "/type/edition", "/type/list", "/type/redirect", "/type/delete"

EVERY_READER = RebuildConfig(include_private_reading_logs=True, min_weighted_entries=1)


class TestRebuildConfig:
    def test_defaults(self):
        config = RebuildConfig()

        assert config.shelf_weights == {ALREADY_READ: 1.0, CURRENTLY_READING: 0.8, WANT_TO_READ: 0.4}
        assert (config.max_books_per_reader, config.min_co_readers, config.min_weighted_entries, config.related_per_work) == (500, 3, 20.0, 12)
        assert (config.list_weight, config.max_books_per_list, config.min_list_owners) == (1.0, 500, 2)
        assert config.max_runtime_minutes == 120

    def test_private_reading_logs_are_left_out_by_default(self):
        assert RebuildConfig().include_private_reading_logs is False

    @pytest.mark.parametrize("min_co_readers", [0, 1, 2])
    def test_rejects_a_co_reader_floor_below_three(self, min_co_readers):
        with pytest.raises(ValueError, match="min_co_readers"):
            RebuildConfig(min_co_readers=min_co_readers)

    @pytest.mark.parametrize("field", ["related_per_work", "batch_size", "max_books_per_reader", "max_books_per_list", "min_list_owners", "max_runtime_minutes"])
    def test_rejects_non_positive_sizes(self, field):
        with pytest.raises(ValueError, match=f"{field} must be positive"):
            RebuildConfig(**{field: 0})

    @pytest.mark.parametrize("field", ["already_read_weight", "currently_reading_weight", "want_to_read_weight", "low_rating_weight", "list_weight"])
    def test_rejects_negative_weights(self, field):
        with pytest.raises(ValueError, match=f"{field} can't be negative"):
            RebuildConfig(**{field: -0.1})

    def test_accepts_a_list_weight_of_zero(self):
        assert RebuildConfig(list_weight=0).list_weight == 0


@pytest.mark.asyncio
async def test_get_related_work_ids_reads_one_works_rows_in_rank_order():
    with patch("openlibrary.core.readers_also_read.fetch_all", new_callable=AsyncMock) as fetch_all:
        fetch_all.return_value = [{"related_work_id": 7}, {"related_work_id": 3}]

        related = await ReadersAlsoRead.get_related_work_ids(42, limit=5)

    assert related == [7, 3]
    (query, params), _kwargs = fetch_all.await_args
    assert query == "SELECT related_work_id FROM readers_also_read WHERE work_id = %(work_id)s ORDER BY rank LIMIT %(limit)s"
    assert params == {"work_id": 42, "limit": 5}


@pytest.mark.asyncio
async def test_a_statement_cancelled_before_the_deadline_is_not_a_timeout():
    conn = AsyncMock()
    conn.execute.side_effect = [None, errors.QueryCanceled()]

    with pytest.raises(errors.QueryCanceled):
        await _execute_by(conn, monotonic() + 60, "SELECT 1")


def _readers(prefix: str, count: int, *works: int, shelf: int = ALREADY_READ) -> list[tuple[str, int, int]]:
    """``count`` readers named ``prefix0``, ``prefix1``... who each logged ``works`` on ``shelf``."""
    return [(f"{prefix}{n}", work, shelf) for n in range(count) for work in works]


async def _shelve(entries: list[tuple[str, int, int]]) -> None:
    async with async_db.connection() as conn, conn.cursor() as cursor:
        await cursor.executemany("INSERT INTO bookshelves_books (username, work_id, bookshelf_id) VALUES (%s, %s, %s)", entries)


async def _rate(username: str, work_id: int, rating: int) -> None:
    await async_db.execute(
        "INSERT INTO ratings (username, work_id, rating) VALUES (%(username)s, %(work_id)s, %(rating)s)",
        {"username": username, "work_id": work_id, "rating": rating},
    )


async def _set_public_readlog(**readers: str) -> None:
    """Store each reader's ``public_readlog`` preference the way infobase's store indexes it."""
    async with async_db.connection() as conn:
        await conn.execute("CREATE TABLE IF NOT EXISTS store (id serial primary key, key text unique, json text)")
        await conn.execute("CREATE TABLE IF NOT EXISTS store_index (id serial primary key, store_id int references store, type text, name text, value text)")
        for username, public_readlog in readers.items():
            cursor = await conn.execute("INSERT INTO store (key, json) VALUES (%(key)s, '{}') RETURNING id", {"key": f"/people/{username}/preferences"})
            row = await cursor.fetchone()
            assert row is not None
            await conn.execute(
                "INSERT INTO store_index (store_id, type, name, value) VALUES (%(id)s, 'preferences', 'public_readlog', %(value)s)",
                {"id": row["id"], "value": public_readlog},
            )


async def _stored() -> dict[int, list[tuple[int, float]]]:
    rows = await async_db.fetch_all("SELECT work_id, related_work_id, score FROM readers_also_read ORDER BY work_id, rank")
    stored: dict[int, list[tuple[int, float]]] = {}
    for row in rows:
        stored.setdefault(row["work_id"], []).append((row["related_work_id"], pytest.approx(row["score"], rel=1e-6)))
    return stored


_INFOBASE_TABLES = (
    "CREATE TABLE thing (id serial primary key, key text unique, type int)",
    "CREATE TABLE property (id serial primary key, type int, name text, UNIQUE (type, name))",
    "CREATE TABLE datum_ref (thing_id int, key_id int, value int, ordering int)",
    "CREATE TABLE datum_str (thing_id int, key_id int, value varchar(2048), ordering int)",
    "CREATE TABLE edition_ref (thing_id int, key_id int, value int, ordering int)",
)


@pytest_asyncio.fixture
async def infobase(pg_db):
    """The infobase tables lists are read from, laid out as infobase creates them."""
    async with async_db.connection() as conn:
        for statement in _INFOBASE_TABLES:
            await conn.execute(statement)
        for type_key in (WORK_TYPE, EDITION_TYPE, LIST_TYPE, REDIRECT_TYPE, DELETE_TYPE):
            await conn.execute("INSERT INTO thing (key) VALUES (%(key)s)", {"key": type_key})


def _work(work_id: int) -> str:
    return f"/works/OL{work_id}W"


def _list(owner: str, list_id: int) -> str:
    return f"/people/{owner}/lists/OL{list_id}L"


async def _thing(conn, key: str, type_key: str) -> int:
    """The id of the thing at ``key``, created with ``type_key`` if it doesn't exist yet."""
    await conn.execute(
        "INSERT INTO thing (key, type) VALUES (%(key)s, (SELECT id FROM thing WHERE key = %(type)s)) ON CONFLICT (key) DO NOTHING",
        {"key": key, "type": type_key},
    )
    cursor = await conn.execute("SELECT id FROM thing WHERE key = %(key)s", {"key": key})
    row = await cursor.fetchone()
    assert row is not None
    return row["id"]


async def _index(conn, table: str, thing_id: int, type_key: str, name: str, value: int | str) -> None:
    """Index one value of a thing's ``name`` property the way infobase does when it saves a document."""
    cursor = await conn.execute(
        "INSERT INTO property (type, name) VALUES ((SELECT id FROM thing WHERE key = %(type)s), %(name)s)"
        " ON CONFLICT (type, name) DO UPDATE SET name = EXCLUDED.name RETURNING id",
        {"type": type_key, "name": name},
    )
    row = await cursor.fetchone()
    assert row is not None
    await conn.execute(
        f"INSERT INTO {table} (thing_id, key_id, value) VALUES (%(thing_id)s, %(key_id)s, %(value)s)",
        {"thing_id": thing_id, "key_id": row["id"], "value": value},
    )


async def _save_list(key: str, *seeds: str, noted: tuple[str, ...] = ()) -> None:
    """Save a list of ``seeds``, plus ``noted`` seeds that carry a note or series position.

    Seeds that don't exist yet are saved as works. Infobase indexes a seed with a
    note under ``seeds.thing`` instead of ``seeds``.
    """
    async with async_db.connection() as conn:
        list_id = await _thing(conn, key, LIST_TYPE)
        for name, keys in (("seeds", seeds), ("seeds.thing", noted)):
            for seed in keys:
                await _index(conn, "datum_ref", list_id, LIST_TYPE, name, await _thing(conn, seed, WORK_TYPE))


async def _save_edition(key: str, work_id: int) -> None:
    async with async_db.connection() as conn:
        edition_id = await _thing(conn, key, EDITION_TYPE)
        await _index(conn, "edition_ref", edition_id, EDITION_TYPE, "works", await _thing(conn, _work(work_id), WORK_TYPE))


async def _merge_work(key: str, into: int) -> None:
    """Turn the work at ``key`` into a redirect to work ``into``, as a work merge does."""
    async with async_db.connection() as conn:
        await _thing(conn, _work(into), WORK_TYPE)
        redirect_id = await _thing(conn, key, REDIRECT_TYPE)
        await conn.execute("UPDATE thing SET type = (SELECT id FROM thing WHERE key = %(type)s) WHERE id = %(id)s", {"type": REDIRECT_TYPE, "id": redirect_id})
        await _index(conn, "datum_str", redirect_id, REDIRECT_TYPE, "location", _work(into))


async def _delete(key: str) -> None:
    """Delete a thing, leaving its index rows behind."""
    await async_db.execute("UPDATE thing SET type = (SELECT id FROM thing WHERE key = %(type)s) WHERE key = %(key)s", {"type": DELETE_TYPE, "key": key})


@pytest.mark.integration
@pytest.mark.usefixtures("infobase")
class TestRebuildIntegration:
    @pytest.mark.asyncio
    async def test_scores_are_jaccard_over_readers_with_a_floor_of_three(self, pg_db):
        await _shelve(_readers("ab", 4, A, B) + _readers("ac", 3, A, C) + _readers("ad", 2, A, D) + _readers("ce", 3, C, E))

        summary = await ReadersAlsoRead.rebuild(RebuildConfig(include_private_reading_logs=True, min_weighted_entries=3))

        assert await _stored() == {
            A: [(B, 4 / 9), (C, 3 / 12)],
            B: [(A, 4 / 9)],
            C: [(E, 3 / 6), (A, 3 / 12)],
            E: [(C, 3 / 6)],
        }
        assert summary == RebuildSummary(eligible_works=4, works_with_related=4, works_with_carousel=0, rows=6)

    @pytest.mark.asyncio
    async def test_a_pair_needs_three_shared_readers_even_between_popular_works(self, pg_db):
        await _shelve(_readers("ab", 2, A, B) + _readers("a", 1, A) + _readers("b", 1, B))

        await ReadersAlsoRead.rebuild(EVERY_READER)

        assert await _stored() == {}

    @pytest.mark.asyncio
    async def test_shelves_weigh_a_reader_in(self, pg_db):
        await _shelve(
            _readers("want", 3, A) + _readers("want", 3, B, shelf=WANT_TO_READ) + _readers("reading", 3, A) + _readers("reading", 3, C, shelf=CURRENTLY_READING)
        )

        await ReadersAlsoRead.rebuild(EVERY_READER)

        assert (await _stored())[A] == [(C, 2.4 / 6), (B, 1.2 / 6)]

    @pytest.mark.asyncio
    async def test_stopped_reading_does_not_count(self, pg_db):
        await _shelve(_readers("r", 3, A) + _readers("r", 3, B, shelf=STOPPED_READING))

        summary = await ReadersAlsoRead.rebuild(EVERY_READER)

        assert await _stored() == {}
        assert summary.eligible_works == 1

    @pytest.mark.asyncio
    async def test_readers_who_log_more_books_count_for_less(self, pg_db):
        heavy_readers = [(f"heavy{n}", work, ALREADY_READ) for n in range(3) for work in (A, C, *range(100 + 10 * n, 108 + 10 * n))]
        await _shelve(_readers("light", 3, A, B) + heavy_readers)

        await ReadersAlsoRead.rebuild(EVERY_READER)

        light, heavy = 1 / math.log(3), 1 / math.log(11)
        assert (await _stored())[A] == [(B, light / (light + heavy)), (C, heavy / (light + heavy))]

    @pytest.mark.asyncio
    async def test_readers_above_the_book_cap_are_left_out(self, pg_db):
        await _shelve(_readers("r", 2, A, C) + [("power", work, ALREADY_READ) for work in (A, C, D, E)])

        await ReadersAlsoRead.rebuild(EVERY_READER)
        assert (await _stored())[A] == [(C, 3 / 3)]

        await ReadersAlsoRead.rebuild(RebuildConfig(include_private_reading_logs=True, min_weighted_entries=1, max_books_per_reader=3))
        assert await _stored() == {}

    @pytest.mark.asyncio
    async def test_a_low_rating_weakens_the_readers_link(self, pg_db):
        await _shelve(_readers("r", 3, A, B))
        await _rate("r0", B, 1)

        await ReadersAlsoRead.rebuild(EVERY_READER)

        assert (await _stored())[A] == [(B, 2.5 / 3)]

    @pytest.mark.asyncio
    async def test_keeps_the_best_matches_and_breaks_ties_by_work(self, pg_db):
        await _shelve(_readers("r", 3, A, B, C, D))

        await ReadersAlsoRead.rebuild(RebuildConfig(include_private_reading_logs=True, min_weighted_entries=1, related_per_work=2))

        assert (await _stored())[A] == [(B, 1.0), (C, 1.0)]

    @pytest.mark.asyncio
    async def test_only_public_reading_logs_count_by_default(self, pg_db):
        await _shelve(_readers("r", 4, A, B))
        await _set_public_readlog(r0="yes", r1="yes", r2="no")

        await ReadersAlsoRead.rebuild(RebuildConfig(min_weighted_entries=1))
        assert await _stored() == {}

        await _set_public_readlog(r3="yes")
        await ReadersAlsoRead.rebuild(RebuildConfig(min_weighted_entries=1))
        assert await _stored() == {A: [(B, 1.0)], B: [(A, 1.0)]}

    @pytest.mark.asyncio
    async def test_private_reading_logs_count_when_included(self, pg_db):
        await _shelve(_readers("r", 3, A, B))
        await _set_public_readlog(r0="no", r1="no")

        await ReadersAlsoRead.rebuild(EVERY_READER)

        assert await _stored() == {A: [(B, 1.0)], B: [(A, 1.0)]}

    @pytest.mark.asyncio
    async def test_replaces_the_previous_rows(self, pg_db):
        await async_db.execute("INSERT INTO readers_also_read (work_id, related_work_id, score, rank) VALUES (99, 98, 0.5, 1)")
        await _shelve(_readers("r", 3, A, B))

        await ReadersAlsoRead.rebuild(EVERY_READER)

        assert await _stored() == {A: [(B, 1.0)], B: [(A, 1.0)]}

    @pytest.mark.asyncio
    async def test_dry_run_reports_without_writing(self, pg_db):
        await async_db.execute("INSERT INTO readers_also_read (work_id, related_work_id, score, rank) VALUES (99, 98, 0.5, 1)")
        await _shelve(_readers("r", 3, A, B, C, D, E, 6, 7))

        summary = await ReadersAlsoRead.rebuild(EVERY_READER, dry_run=True)

        assert summary == RebuildSummary(eligible_works=7, works_with_related=7, works_with_carousel=7, rows=42)
        assert await _stored() == {99: [(98, 0.5)]}

    @pytest.mark.asyncio
    async def test_skips_while_another_rebuild_is_running(self, pg_db):
        await async_db.execute("INSERT INTO readers_also_read (work_id, related_work_id, score, rank) VALUES (99, 98, 0.5, 1)")
        await _shelve(_readers("r", 3, A, B))

        async with async_db.connection() as running:
            await running.execute("SELECT pg_advisory_xact_lock(hashtext('readers_also_read'))")
            assert await ReadersAlsoRead.rebuild(EVERY_READER) is None

        assert await _stored() == {99: [(98, 0.5)]}
        assert await ReadersAlsoRead.rebuild(EVERY_READER) is not None

    @pytest.mark.asyncio
    async def test_scores_every_eligible_work_across_batches(self, pg_db):
        await _shelve(_readers("ab", 3, A, B) + _readers("cd", 3, C, D))

        summary = await ReadersAlsoRead.rebuild(RebuildConfig(include_private_reading_logs=True, min_weighted_entries=1, batch_size=1))

        assert summary == RebuildSummary(eligible_works=4, works_with_related=4, works_with_carousel=0, rows=4)

    @pytest.mark.asyncio
    async def test_get_related_work_ids_returns_the_stored_ranking(self, pg_db):
        await _shelve(_readers("abc", 4, A, B, C) + _readers("ab", 2, A, B))

        await ReadersAlsoRead.rebuild(EVERY_READER)

        assert await ReadersAlsoRead.get_related_work_ids(A) == [B, C]
        assert await ReadersAlsoRead.get_related_work_ids(A, limit=1) == [B]
        assert await ReadersAlsoRead.get_related_work_ids(E) == []


def _damping(books: int) -> float:
    return 1 / math.log(1 + books)


@pytest.mark.integration
@pytest.mark.usefixtures("infobase")
class TestListsIntegration:
    @pytest.mark.asyncio
    async def test_a_list_counts_like_a_reader_damped_by_its_size(self, pg_db):
        for owner, list_id in (("x", 1), ("y", 2)):
            await _save_list(_list(owner, list_id), _work(A), _work(B))
        for owner, list_id in (("z", 3), ("w", 4)):
            await _save_list(_list(owner, list_id), _work(A), _work(C), _work(D), _work(E))

        await ReadersAlsoRead.rebuild(EVERY_READER)

        short, long = _damping(2), _damping(4)
        stored = await _stored()
        assert stored[A] == [(B, short / (short + long)), (C, long / (short + long)), (D, long / (short + long)), (E, long / (short + long))]
        assert stored[C] == [(D, 1.0), (E, 1.0), (A, long / (short + long))]

    @pytest.mark.asyncio
    async def test_a_pair_needs_lists_by_two_people_and_each_person_counts_once(self, pg_db):
        await _save_list(_list("x", 1), _work(A), _work(B))
        await _save_list(_list("x", 2), _work(A), _work(B), _work(C))

        await ReadersAlsoRead.rebuild(EVERY_READER)
        assert await _stored() == {}

        await _save_list(_list("y", 3), _work(A), _work(B))
        await ReadersAlsoRead.rebuild(EVERY_READER)
        assert await _stored() == {A: [(B, 1.0)], B: [(A, 1.0)]}

    @pytest.mark.asyncio
    async def test_editions_and_merged_works_count_for_their_work(self, pg_db):
        await _save_edition("/books/OL1M", A)
        await _merge_work(_work(9), into=B)
        async with async_db.connection() as conn:
            await _thing(conn, "/authors/OL1A", "/type/author")
        await _save_list(_list("x", 1), "/books/OL1M", _work(9), "/authors/OL1A")
        await _save_list(_list("y", 2), _work(A), "/books/OL1M", _work(B))

        await ReadersAlsoRead.rebuild(EVERY_READER)

        assert await _stored() == {A: [(B, 1.0)], B: [(A, 1.0)]}

    @pytest.mark.asyncio
    async def test_seeds_with_notes_count_like_plain_seeds(self, pg_db):
        await _save_list(_list("x", 1), _work(A), _work(B))
        await _save_list(_list("y", 2), _work(A), noted=(_work(B),))

        await ReadersAlsoRead.rebuild(EVERY_READER)

        assert await _stored() == {A: [(B, 1.0)], B: [(A, 1.0)]}

    @pytest.mark.asyncio
    async def test_a_pair_needs_two_people_listing_both_works(self, pg_db):
        await _save_list(_list("x", 1), _work(A), _work(B))
        await _save_list(_list("y", 2), _work(A))
        await _save_list(_list("z", 3), _work(B))

        await ReadersAlsoRead.rebuild(EVERY_READER)

        assert await _stored() == {}

    @pytest.mark.asyncio
    async def test_reading_logs_still_need_three_readers_when_lists_share_the_pair(self, pg_db):
        await _shelve(_readers("ab", 2, A, B) + _readers("a", 1, A) + _readers("b", 1, B))
        await _save_list(_list("x", 1), _work(A), _work(B))
        await _save_list(_list("y", 2), _work(A), _work(B))
        two, one = _damping(2), _damping(1)

        await ReadersAlsoRead.rebuild(EVERY_READER)
        assert await _stored() == {A: [(B, 2 * two / (6 * two + 2 * one))], B: [(A, 2 * two / (6 * two + 2 * one))]}

        await _shelve(_readers("ab2-", 1, A, B))
        await ReadersAlsoRead.rebuild(EVERY_READER)
        assert await _stored() == {A: [(B, 5 * two / (5 * two + 2 * one))], B: [(A, 5 * two / (5 * two + 2 * one))]}

    @pytest.mark.asyncio
    async def test_lists_above_the_size_cap_are_left_out(self, pg_db):
        for owner, list_id in (("x", 1), ("y", 2)):
            await _save_list(_list(owner, list_id), _work(A), _work(B), _work(C), _work(D))

        await ReadersAlsoRead.rebuild(RebuildConfig(include_private_reading_logs=True, min_weighted_entries=1, max_books_per_list=3))
        assert await _stored() == {}

        await ReadersAlsoRead.rebuild(EVERY_READER)
        assert (await _stored())[A] == [(B, 1.0), (C, 1.0), (D, 1.0)]

    @pytest.mark.asyncio
    async def test_deleted_lists_are_left_out(self, pg_db):
        await _save_list(_list("x", 1), _work(A), _work(B))
        await _save_list(_list("y", 2), _work(A), _work(B))
        await _delete(_list("y", 2))

        await ReadersAlsoRead.rebuild(EVERY_READER)

        assert await _stored() == {}

    @pytest.mark.asyncio
    async def test_a_list_weight_of_zero_reads_reading_logs_only(self, pg_db):
        await _shelve(_readers("r", 3, A, B))
        await _save_list(_list("x", 1), _work(A), _work(C))
        await _save_list(_list("y", 2), _work(A), _work(C))
        await async_db.execute("DROP TABLE datum_ref")

        await ReadersAlsoRead.rebuild(RebuildConfig(include_private_reading_logs=True, min_weighted_entries=1, list_weight=0))

        assert await _stored() == {A: [(B, 1.0)], B: [(A, 1.0)]}


@pytest.mark.integration
@pytest.mark.usefixtures("infobase")
class TestRebuildTimeLimit:
    @pytest.mark.asyncio
    async def test_stops_and_keeps_the_previous_rows_once_out_of_time(self, pg_db):
        await async_db.execute("INSERT INTO readers_also_read (work_id, related_work_id, score, rank) VALUES (99, 98, 0.5, 1)")
        await _shelve(_readers("r", 3, A, B))

        with (
            patch("openlibrary.core.readers_also_read.monotonic", side_effect=chain([0.0], repeat(10_000.0))),
            pytest.raises(RebuildTimeoutError),
        ):
            await ReadersAlsoRead.rebuild(EVERY_READER)

        assert await _stored() == {99: [(98, 0.5)]}
        assert await ReadersAlsoRead.rebuild(EVERY_READER) is not None

    @pytest.mark.asyncio
    async def test_cancels_a_statement_still_running_at_the_deadline(self, pg_db):
        with pytest.raises(RebuildTimeoutError) as raised:
            async with async_db.connection() as conn:
                await _execute_by(conn, monotonic() + 0.2, "SELECT pg_sleep(5)")

        assert isinstance(raised.value.__cause__, errors.QueryCanceled)

    @pytest.mark.asyncio
    async def test_leaves_no_statement_timeout_on_the_pooled_connection(self, pg_db):
        await _shelve(_readers("r", 3, A, B))

        await ReadersAlsoRead.rebuild(EVERY_READER)

        assert await async_db.fetch_val("SHOW statement_timeout") == "0"
