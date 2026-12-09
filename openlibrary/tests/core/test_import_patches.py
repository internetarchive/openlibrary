"""Tests for the v1 Patches service layer (:mod:`openlibrary.core.imports.patches`).

The create/get/list units run against real postgres (``pg_db``) on the async pool,
exactly as in production -- no DB mock. Routing and the ``submit_patches``
transaction contract are proved in ``test_import_patches_routing.py``.
"""

from __future__ import annotations

import json

import pytest
import pytest_asyncio

from openlibrary.core.async_db import connection, fetch_one
from openlibrary.core.async_db import execute as async_execute
from openlibrary.core.imports import Batch
from openlibrary.core.imports import patches as import_patches

#: ``import_batch`` / ``import_item`` live in the infobase schema (not the
#: ``core/schema.sql`` that ``pg_db`` loads), so they are created inline, with the
#: additive ``import_batch.project_id`` column from this workstream.
_IMPORT_BATCH_DDL = """
CREATE TABLE import_batch (
    id serial primary key,
    name text,
    submitter text,
    project_id integer default null,
    submit_time timestamp without time zone default (current_timestamp at time zone 'utc')
);
"""

_IMPORT_ITEM_DDL = """
CREATE TABLE import_item (
    id serial primary key,
    batch_id integer references import_batch,
    added_time timestamp without time zone default (current_timestamp at time zone 'utc'),
    import_time timestamp without time zone,
    status text default 'pending',
    error text,
    ia_id text,
    data text,
    ol_key text,
    comments text,
    submitter text,
    UNIQUE (batch_id, ia_id)
);
"""


@pytest_asyncio.fixture
async def import_pg(pg_db):
    """``pg_db`` plus the inline import_batch / import_item tables."""
    await async_execute(_IMPORT_BATCH_DDL)
    await async_execute(_IMPORT_ITEM_DDL)
    return pg_db


def book_record(title: str = "The Wind in the Willows") -> dict:
    return {
        "title": title,
        "source_records": ["bookservice:9781234567897"],
        "authors": [{"name": "Kenneth Grahame"}],
        "publishers": ["Methuen"],
        "publish_date": "1908",
    }


async def _make_batch(submitter: str = "bookservice") -> Batch:
    """Mint a Batch row directly (the non-routing units don't exercise resolve_batch)."""
    row = await fetch_one(
        "INSERT INTO import_batch (name, submitter) VALUES (%(name)s, %(submitter)s) RETURNING id",
        {"name": f"test:{submitter}", "submitter": submitter},
    )
    assert row is not None
    return Batch({"id": row["id"]})


class TestRouting:
    def test_project_label_strips_people_prefix(self):
        assert import_patches.project_label("/people/bookservice") == "bookservice-default"
        assert import_patches.project_label("bookservice") == "bookservice-default"

    # resolve_batch's routing is proved against postgres in test_import_patches_routing.py.


class TestDetectPatchKind:
    def test_book_record_is_create(self):
        assert import_patches.detect_patch_kind(book_record()) == "create"

    def test_based_on_is_edit(self):
        assert import_patches.detect_patch_kind({"work": "/works/OL1W", "based_on": 3, "set": {"title": "x"}}) == "edit"

    def test_value_ops_are_edit(self):
        for op in ("set", "add", "remove", "unset"):
            assert import_patches.detect_patch_kind({op: {"title": "x"}}) == "edit"

    def test_explicit_op_wins(self):
        assert import_patches.detect_patch_kind({"op": "move", "anything": 1}) == "move"
        assert import_patches.detect_patch_kind({"op": "create", "based_on": 3}) == "create"


@pytest.mark.integration
class TestCreatePatch:
    @pytest.mark.asyncio
    async def test_real_write_lands_in_needs_review(self, import_pg):
        batch = await _make_batch("bookservice")
        async with connection() as conn:
            receipt = await import_patches.create_patch(conn, batch, book_record(), submitter="bookservice")

        assert receipt["status"] == "needs_review"
        assert receipt["batch_id"] == batch.id
        assert receipt["patch_id"].isdigit()

        # The row is really in the DB, holding the record for the Courier.
        row = await fetch_one("SELECT status, submitter, data FROM import_item WHERE id = %(id)s", {"id": int(receipt["patch_id"])})
        assert row is not None
        assert row["status"] == "needs_review"
        assert row["submitter"] == "bookservice"
        assert json.loads(row["data"])["title"] == "The Wind in the Willows"

    @pytest.mark.asyncio
    async def test_uuid_becomes_ia_id(self, import_pg):
        batch = await _make_batch("bookservice")
        async with connection() as conn:
            receipt = await import_patches.create_patch(conn, batch, book_record(), submitter="bookservice", uuid="bookservice:9781234567897")
        assert receipt["uuid"] == "bookservice:9781234567897"

    @pytest.mark.asyncio
    async def test_missing_uuid_is_minted(self, import_pg):
        batch = await _make_batch("bookservice")
        async with connection() as conn:
            receipt = await import_patches.create_patch(conn, batch, book_record(), submitter="bookservice")
        assert receipt["uuid"].startswith("patch:")

    @pytest.mark.asyncio
    async def test_idempotent_on_uuid(self, import_pg):
        """Resubmitting the same uuid to the same batch returns the same patch, not a duplicate."""
        batch = await _make_batch("bookservice")
        async with connection() as conn:
            first = await import_patches.create_patch(conn, batch, book_record(), submitter="bookservice", uuid="dedup-key")
        async with connection() as conn:
            second = await import_patches.create_patch(conn, batch, book_record("A Different Title"), submitter="bookservice", uuid="dedup-key")

        assert first["patch_id"] == second["patch_id"]
        count = await fetch_one("SELECT COUNT(*) AS c FROM import_item", {})
        assert count["c"] == 1
        # The first write wins; the retry does not overwrite.
        row = await fetch_one("SELECT data FROM import_item WHERE id = %(id)s", {"id": int(first["patch_id"])})
        assert json.loads(row["data"])["title"] == "The Wind in the Willows"

    @pytest.mark.asyncio
    async def test_non_object_record_raises_patch_error(self, import_pg):
        batch = await _make_batch("bookservice")
        async with connection() as conn:
            with pytest.raises(import_patches.PatchError) as exc:
                await import_patches.create_patch(conn, batch, ["not", "an", "object"], submitter="bookservice", uuid="u1")  # type: ignore[arg-type]
        assert exc.value.code == "type-error"
        assert exc.value.uuid == "u1"


@pytest.mark.integration
class TestGetPatch:
    @pytest.mark.asyncio
    async def test_get_patch_round_trips(self, import_pg):
        batch = await _make_batch("bookservice")
        async with connection() as conn:
            receipt = await import_patches.create_patch(conn, batch, book_record(), submitter="bookservice", uuid="u-get")
        fetched = await import_patches.get_patch(int(receipt["patch_id"]))

        assert fetched is not None
        assert fetched["patch_id"] == receipt["patch_id"]
        assert fetched["status"] == "needs_review"
        assert fetched["uuid"] == "u-get"
        assert fetched["submitter"] == "bookservice"
        assert fetched["project"] == "bookservice-default"

    @pytest.mark.asyncio
    async def test_get_missing_patch_is_none(self, import_pg):
        assert await import_patches.get_patch(999999) is None

    @pytest.mark.asyncio
    async def test_applied_patch_surfaces_ol_key(self, import_pg):
        batch = await _make_batch("bookservice")
        async with connection() as conn:
            receipt = await import_patches.create_patch(conn, batch, book_record(), submitter="bookservice", uuid="u-applied")
        await async_execute(
            "UPDATE import_item SET status = 'created', ol_key = '/books/OL1M' WHERE id = %(id)s",
            {"id": int(receipt["patch_id"])},
        )

        fetched = await import_patches.get_patch(int(receipt["patch_id"]))
        assert fetched["status"] == "created"
        assert fetched["ol_key"] == "/books/OL1M"


@pytest.mark.integration
class TestListPatches:
    async def _seed(self):
        batch_a = await _make_batch("alice")
        batch_b = await _make_batch("bob")
        async with connection() as conn:
            await import_patches.create_patch(conn, batch_a, book_record(), submitter="alice", uuid="a1")
            await import_patches.create_patch(conn, batch_a, book_record(), submitter="alice", uuid="a2")
            await import_patches.create_patch(conn, batch_b, book_record(), submitter="bob", uuid="b1")

    @pytest.mark.asyncio
    async def test_list_is_scoped_to_submitter(self, import_pg):
        await self._seed()
        total, patches = await import_patches.list_patches("alice")
        assert total == 2
        assert {p["uuid"] for p in patches} == {"a1", "a2"}

    @pytest.mark.asyncio
    async def test_scope_all_widens_listing(self, import_pg):
        await self._seed()
        total, patches = await import_patches.list_patches("alice", scope_all=True)
        assert total == 3
        assert {p["uuid"] for p in patches} == {"a1", "a2", "b1"}

    @pytest.mark.asyncio
    async def test_status_filter(self, import_pg):
        await self._seed()
        # Move one of alice's patches off needs_review.
        target = next(p for p in (await import_patches.list_patches("alice"))[1] if p["uuid"] == "a1")
        await async_execute("UPDATE import_item SET status = 'pending' WHERE id = %(id)s", {"id": int(target["patch_id"])})

        total_review, _ = await import_patches.list_patches("alice", status="needs_review")
        total_pending, pending = await import_patches.list_patches("alice", status="pending")
        assert total_review == 1
        assert total_pending == 1
        assert pending[0]["uuid"] == "a1"

    @pytest.mark.asyncio
    async def test_newest_first(self, import_pg):
        await self._seed()
        _, patches = await import_patches.list_patches("alice")
        # a2 was inserted after a1, so it has the higher id and comes first.
        assert patches[0]["uuid"] == "a2"

    @pytest.mark.asyncio
    async def test_uuid_filter(self, import_pg):
        await self._seed()
        total, patches = await import_patches.list_patches("alice", uuid="a1")
        assert total == 1
        assert patches[0]["uuid"] == "a1"
        # The uuid filter respects the submitter scope: bob's "b1" is invisible to alice.
        total_other, _ = await import_patches.list_patches("alice", uuid="b1")
        assert total_other == 0
