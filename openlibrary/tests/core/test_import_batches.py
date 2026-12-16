"""Tests for the v1 Batches service layer (:mod:`openlibrary.core.imports.batches`).

``derive_status`` is pure and unit-tested; the CRUD runs against real postgres
via the ``pg_db`` fixture. ``import_batch`` and ``import_item`` are not in
``schema.sql`` (which ``pg_db`` loads), so the integration tests create them
inline, verbatim from the production DDL.
"""

from __future__ import annotations

from typing import Final

import pytest

from openlibrary.core.async_db import execute as async_execute
from openlibrary.core.async_db import fetch_one as async_fetch_one
from openlibrary.core.imports import batches as import_batches
from openlibrary.core.imports.batches import (
    STATUS_COMPLETE,
    STATUS_EMPTY,
    STATUS_FAILED,
    STATUS_NEEDS_REVIEW,
    STATUS_PROCESSING,
    BatchError,
    derive_status,
)

#: Verbatim from ``openlibrary/core/infobase_schema.sql`` / ``schema.py``.
_IMPORT_BATCH_DDL: Final = """
CREATE TABLE import_batch (
    id serial primary key,
    name text,
    submitter text,
    project_id integer default null,
    submit_time timestamp without time zone default (current_timestamp at time zone 'utc')
);
"""

_IMPORT_ITEM_DDL: Final = """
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


async def _schema() -> None:
    await async_execute(_IMPORT_BATCH_DDL)
    await async_execute(_IMPORT_ITEM_DDL)


async def _add_item(batch_id: int, ia_id: str, status: str) -> None:
    await async_execute(
        "INSERT INTO import_item (batch_id, ia_id, status) VALUES (%(b)s, %(i)s, %(s)s)",
        {"b": batch_id, "i": ia_id, "s": status},
    )


# --- derive_status (pure) ---------------------------------------------------


class TestDeriveStatus:
    def test_no_items_is_empty(self):
        assert derive_status({}) == STATUS_EMPTY

    def test_needs_review_wins(self):
        # needs_review outranks in-flight and terminal items.
        assert derive_status({"needs_review": 1, "pending": 5, "created": 9}) == STATUS_NEEDS_REVIEW

    def test_in_flight_is_processing(self):
        for status in ("pending", "processing", "staged"):
            assert derive_status({status: 2, "created": 1}) == STATUS_PROCESSING

    def test_in_flight_outranks_failed(self):
        # Still being worked, even though some items already failed.
        assert derive_status({"pending": 1, "failed": 2}) == STATUS_PROCESSING

    def test_failed_present_and_settled_is_failed(self):
        # Nothing in flight, but errors to surface -- not a silent "complete".
        assert derive_status({"failed": 1, "created": 3}) == STATUS_FAILED

    def test_all_success_is_complete(self):
        assert derive_status({"created": 3, "found": 2, "modified": 1}) == STATUS_COMPLETE

    def test_zero_counts_do_not_trip_a_status(self):
        # A literal 0 count must not read as "has items of this status".
        assert derive_status({"needs_review": 0, "pending": 0, "failed": 0, "created": 4}) == STATUS_COMPLETE


# --- create_batch -----------------------------------------------------------


@pytest.mark.integration
class TestCreateBatch:
    @pytest.mark.asyncio
    async def test_create_auto_creates_default_project_and_stamps_it(self, pg_db):
        await _schema()
        receipt = await import_batches.create_batch("/people/alice")

        assert receipt["project"] == "default"
        assert receipt["project_id"] is not None
        assert receipt["status"] == STATUS_EMPTY
        assert receipt["counts"] == {}
        assert receipt["submitter"] == "/people/alice"
        assert receipt["added_time"] is not None

        # The batch row carries the default Project's id (the reverse link).
        row = await async_fetch_one(
            "SELECT b.project_id, p.name, p.owner FROM import_batch b JOIN import_projects p ON b.project_id = p.id WHERE b.id = %(id)s",
            {"id": receipt["batch_id"]},
        )
        assert row["name"] == "default"
        assert row["owner"] == "/people/alice"

    @pytest.mark.asyncio
    async def test_create_uses_given_name(self, pg_db):
        await _schema()
        receipt = await import_batches.create_batch("/people/alice", name="my-import-2026")
        assert receipt["name"] == "my-import-2026"

    @pytest.mark.asyncio
    async def test_create_generates_a_name_when_omitted(self, pg_db):
        await _schema()
        receipt = await import_batches.create_batch("/people/alice")
        assert receipt["name"].startswith("batch:/people/alice:")

    @pytest.mark.asyncio
    async def test_create_in_a_given_existing_project(self, pg_db):
        await _schema()
        from openlibrary.core.imports.projects import ImportProjects  # noqa: PLC0415

        project = await ImportProjects.create("/people/alice", name="poetry")
        receipt = await import_batches.create_batch("/people/alice", project_id=project.id)
        assert receipt["project_id"] == project.id
        assert receipt["project"] == "poetry"

    @pytest.mark.asyncio
    async def test_create_in_unknown_project_raises_not_found(self, pg_db):
        await _schema()
        with pytest.raises(BatchError) as exc:
            await import_batches.create_batch("/people/alice", project_id=999999)
        assert exc.value.code == "not-found"

    @pytest.mark.asyncio
    async def test_cannot_create_in_another_owners_project(self, pg_db):
        await _schema()
        from openlibrary.core.imports.projects import ImportProjects  # noqa: PLC0415

        bobs = await ImportProjects.create("/people/bob", name="bobs-project")
        # alice may not file a Batch under bob's Project -- hidden as not-found.
        with pytest.raises(BatchError) as exc:
            await import_batches.create_batch("/people/alice", project_id=bobs.id)
        assert exc.value.code == "not-found"

    @pytest.mark.asyncio
    async def test_each_create_is_a_distinct_batch(self, pg_db):
        await _schema()
        a = await import_batches.create_batch("/people/alice")
        b = await import_batches.create_batch("/people/alice")
        assert a["batch_id"] != b["batch_id"]


# --- get_batch --------------------------------------------------------------


@pytest.mark.integration
class TestGetBatch:
    @pytest.mark.asyncio
    async def test_get_returns_project_counts_and_status(self, pg_db):
        await _schema()
        created = await import_batches.create_batch("/people/alice", name="b1")
        bid = created["batch_id"]
        await _add_item(bid, "x:1", "needs_review")
        await _add_item(bid, "x:2", "needs_review")
        await _add_item(bid, "x:3", "created")

        batch = await import_batches.get_batch(bid)
        assert batch["project"] == "default"
        assert batch["project_id"] == created["project_id"]
        assert batch["counts"] == {"needs_review": 2, "created": 1}
        assert batch["status"] == STATUS_NEEDS_REVIEW
        assert batch["name"] == "b1"

    @pytest.mark.asyncio
    async def test_get_rolls_up_failed_when_settled(self, pg_db):
        await _schema()
        created = await import_batches.create_batch("/people/alice")
        bid = created["batch_id"]
        await _add_item(bid, "f:1", "failed")
        await _add_item(bid, "f:2", "created")
        batch = await import_batches.get_batch(bid)
        assert batch["status"] == STATUS_FAILED

    @pytest.mark.asyncio
    async def test_get_missing_returns_none(self, pg_db):
        await _schema()
        assert await import_batches.get_batch(999999) is None

    @pytest.mark.asyncio
    async def test_empty_batch_has_empty_status(self, pg_db):
        await _schema()
        created = await import_batches.create_batch("/people/alice")
        batch = await import_batches.get_batch(created["batch_id"])
        assert batch["status"] == STATUS_EMPTY
        assert batch["counts"] == {}


# --- list_batches -----------------------------------------------------------


@pytest.mark.integration
class TestListBatches:
    @pytest.mark.asyncio
    async def test_scope_mine_only_returns_own_batches(self, pg_db):
        await _schema()
        await import_batches.create_batch("/people/alice", name="a1")
        await import_batches.create_batch("/people/bob", name="b1")

        total, batches = await import_batches.list_batches("/people/alice")
        assert total == 1
        assert [b["name"] for b in batches] == ["a1"]
        assert batches[0]["submitter"] == "/people/alice"

    @pytest.mark.asyncio
    async def test_scope_all_returns_everyones(self, pg_db):
        await _schema()
        await import_batches.create_batch("/people/alice", name="a1")
        await import_batches.create_batch("/people/bob", name="b1")

        total, batches = await import_batches.list_batches("/people/alice", scope_all=True)
        assert total == 2
        assert {b["submitter"] for b in batches} == {"/people/alice", "/people/bob"}

    @pytest.mark.asyncio
    async def test_newest_first(self, pg_db):
        await _schema()
        first = await import_batches.create_batch("/people/alice", name="old")
        second = await import_batches.create_batch("/people/alice", name="new")
        _total, batches = await import_batches.list_batches("/people/alice")
        assert [b["batch_id"] for b in batches] == [second["batch_id"], first["batch_id"]]

    @pytest.mark.asyncio
    async def test_status_filter_keeps_only_matching_batches_but_full_counts(self, pg_db):
        await _schema()
        reviewed = await import_batches.create_batch("/people/alice", name="has-review")
        done = await import_batches.create_batch("/people/alice", name="all-done")
        await _add_item(reviewed["batch_id"], "r:1", "needs_review")
        await _add_item(reviewed["batch_id"], "r:2", "created")
        await _add_item(done["batch_id"], "d:1", "created")

        total, batches = await import_batches.list_batches("/people/alice", status="needs_review")
        assert total == 1
        assert batches[0]["name"] == "has-review"
        # The filter narrows which batches appear, not their reported counts.
        assert batches[0]["counts"] == {"needs_review": 1, "created": 1}

    @pytest.mark.asyncio
    async def test_project_filter_scopes_to_given_project(self, pg_db):
        await _schema()
        from openlibrary.core.imports.projects import ImportProjects  # noqa: PLC0415

        poetry = await ImportProjects.create("/people/alice", name="poetry")
        await import_batches.create_batch("/people/alice", name="in-poetry", project_id=poetry.id)
        await import_batches.create_batch("/people/alice", name="in-default")

        total, batches = await import_batches.list_batches("/people/alice", project_id=poetry.id)
        assert total == 1
        assert batches[0]["name"] == "in-poetry"

    @pytest.mark.asyncio
    async def test_project_filter_still_owner_scoped_when_not_scope_all(self, pg_db):
        await _schema()
        from openlibrary.core.imports.projects import ImportProjects  # noqa: PLC0415

        # alice filtering by bob's project_id (scope=mine) sees nothing: the owner
        # scope excludes bob's batches regardless of the project filter.
        bobs = await ImportProjects.create("/people/bob", name="bobs")
        await import_batches.create_batch("/people/bob", name="b-batch", project_id=bobs.id)

        total, batches = await import_batches.list_batches("/people/alice", project_id=bobs.id)
        assert total == 0
        assert batches == []

    @pytest.mark.asyncio
    async def test_project_filter_crosses_owners_under_scope_all(self, pg_db):
        await _schema()
        from openlibrary.core.imports.projects import ImportProjects  # noqa: PLC0415

        bobs = await ImportProjects.create("/people/bob", name="bobs")
        await import_batches.create_batch("/people/bob", name="b-batch", project_id=bobs.id)

        total, batches = await import_batches.list_batches("/people/alice", project_id=bobs.id, scope_all=True)
        assert total == 1
        assert batches[0]["name"] == "b-batch"

    @pytest.mark.asyncio
    async def test_pagination(self, pg_db):
        await _schema()
        for n in range(5):
            await import_batches.create_batch("/people/alice", name=f"b{n}")
        total, page = await import_batches.list_batches("/people/alice", limit=2, offset=0)
        assert total == 5
        assert len(page) == 2


# --- count_needs_review_batches ---------------------------------------------


@pytest.mark.integration
class TestCountNeedsReviewBatches:
    @pytest.mark.asyncio
    async def test_counts_distinct_batches_awaiting_review(self, pg_db):
        await _schema()
        reviewed = await import_batches.create_batch("/people/alice", name="r")
        also = await import_batches.create_batch("/people/bob", name="a")
        done = await import_batches.create_batch("/people/alice", name="d")
        # Two items in one needs_review Batch count that Batch once.
        await _add_item(reviewed["batch_id"], "r:1", "needs_review")
        await _add_item(reviewed["batch_id"], "r:2", "needs_review")
        await _add_item(also["batch_id"], "a:1", "needs_review")
        await _add_item(done["batch_id"], "d:1", "created")

        assert await import_batches.count_needs_review_batches() == 2

    @pytest.mark.asyncio
    async def test_zero_when_nothing_awaits_review(self, pg_db):
        await _schema()
        bid = (await import_batches.create_batch("/people/alice"))["batch_id"]
        await _add_item(bid, "x:1", "created")
        assert await import_batches.count_needs_review_batches() == 0
