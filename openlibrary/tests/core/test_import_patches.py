"""Tests for the v1 Patches service layer (:mod:`openlibrary.core.import_patches`).

These run against a real in-memory SQLite ``import_batch`` / ``import_item``
schema (the same fixture shape as :mod:`test_imports_refresh`), so a "real write
landing in needs_review" is exercised end to end — no DB mock.

**Routing is proved elsewhere.** Since #14961, ``resolve_batch`` routes through the
async ``import_projects`` postgres pool, so the create/get/list units here mint a
Batch directly (``_mint_batch``) instead of calling ``resolve_batch`` — they test
Patch writes, not routing. Default-project / current-cycle routing and the
``submit_patches`` transaction contract (including the benign orphan-Batch edge) are
proved against real postgres in ``test_import_patches_routing.py``.
"""

from __future__ import annotations

import json
from typing import Final

import pytest
import web

from openlibrary.core import import_patches
from openlibrary.core.db import get_db
from openlibrary.core.imports import Batch

IMPORT_BATCH_DDL: Final = "CREATE TABLE import_batch (id integer primary key, name text, submitter text, submit_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP);"
IMPORT_ITEM_DDL: Final = """
CREATE TABLE import_item (
    id integer primary key, batch_id integer, added_time timestamp DEFAULT CURRENT_TIMESTAMP, import_time timestamp,
    status text default 'pending', error text, ia_id text, data text, ol_key text,
    comments text, submitter text, UNIQUE (batch_id, ia_id)
);
"""


@pytest.fixture
def import_db():
    web.config.db_parameters = {"dbn": "sqlite", "db": ":memory:"}
    db = get_db()
    for table in ("import_item", "import_batch"):
        db.query(f"DROP TABLE IF EXISTS {table};")
    for ddl in (IMPORT_BATCH_DDL, IMPORT_ITEM_DDL):
        db.query(ddl)
    yield db
    for table in ("import_item", "import_batch"):
        db.query(f"DROP TABLE IF EXISTS {table};")


def book_record(title: str = "The Wind in the Willows") -> dict:
    return {
        "title": title,
        "source_records": ["bookservice:9781234567897"],
        "authors": [{"name": "Kenneth Grahame"}],
        "publishers": ["Methuen"],
        "publish_date": "1908",
    }


def _mint_batch(submitter: str = "bookservice") -> Batch:
    """Mint a Batch directly for the non-routing unit tests.

    These tests write/get/list Patches against a real SQLite row; they do NOT
    exercise routing. Since #14961 ``resolve_batch`` routes through the async
    ``import_projects`` postgres pool, so calling it here would require postgres —
    the real routing is proved in ``test_import_patches_routing.py``. Here we just
    need *a* Batch to land Patches in.
    """
    return Batch.new(f"test:{submitter}", submitter=submitter)


class TestRouting:
    def test_project_label_strips_people_prefix(self):
        assert import_patches.project_label("/people/bookservice") == "bookservice-default"
        assert import_patches.project_label("bookservice") == "bookservice-default"

    # resolve_batch's routing (default-project, current-cycle reuse, lazy-create,
    # the returned project label) now needs the async postgres pool and is proved in
    # test_import_patches_routing.py. The old sqlite "one Batch per submit" test was
    # dropped: same-cycle submits now REUSE the Project's open Batch by design.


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


class TestCreatePatch:
    def test_real_write_lands_in_needs_review(self, import_db):
        batch = _mint_batch("bookservice")
        receipt = import_patches.create_patch(batch, book_record(), submitter="bookservice")

        assert receipt["status"] == "needs_review"
        assert receipt["batch_id"] == batch.id
        assert receipt["patch_id"].isdigit()

        # The row is really in the DB, holding the record for the Courier.
        rows = import_db.select("import_item", where="id=$id", vars={"id": int(receipt["patch_id"])})
        row = rows[0]
        assert row.status == "needs_review"
        assert row.submitter == "bookservice"
        assert json.loads(row.data)["title"] == "The Wind in the Willows"

    def test_uuid_becomes_ia_id(self, import_db):
        batch = _mint_batch("bookservice")
        receipt = import_patches.create_patch(batch, book_record(), submitter="bookservice", uuid="bookservice:9781234567897")
        assert receipt["uuid"] == "bookservice:9781234567897"

    def test_missing_uuid_is_minted(self, import_db):
        batch = _mint_batch("bookservice")
        receipt = import_patches.create_patch(batch, book_record(), submitter="bookservice")
        assert receipt["uuid"].startswith("patch:")

    def test_idempotent_on_uuid(self, import_db):
        """Resubmitting the same uuid to the same batch returns the same patch, not a duplicate."""
        batch = _mint_batch("bookservice")
        first = import_patches.create_patch(batch, book_record(), submitter="bookservice", uuid="dedup-key")
        second = import_patches.create_patch(batch, book_record("A Different Title"), submitter="bookservice", uuid="dedup-key")

        assert first["patch_id"] == second["patch_id"]
        count = import_db.query("SELECT COUNT(*) AS c FROM import_item", vars={})[0].c
        assert count == 1
        # The first write wins; the retry does not overwrite.
        row = import_db.select("import_item", where="id=$id", vars={"id": int(first["patch_id"])})[0]
        assert json.loads(row.data)["title"] == "The Wind in the Willows"

    def test_non_object_record_raises_patch_error(self, import_db):
        batch = _mint_batch("bookservice")
        with pytest.raises(import_patches.PatchError) as exc:
            import_patches.create_patch(batch, ["not", "an", "object"], submitter="bookservice", uuid="u1")  # type: ignore[arg-type]
        assert exc.value.code == "type-error"
        assert exc.value.uuid == "u1"


# ``submit_patches`` resolves a Batch via ``resolve_batch`` (async postgres routing
# since #14961), so its transaction contract — Patches all-or-nothing, and the benign
# empty orphan-Batch on the mint path — is proved against real postgres in
# test_import_patches_routing.py (TestSubmitPatchesTransaction there). The import_item
# atomicity assertion (0 rows on a mid-submit failure) is SACRED and preserved there.


class TestGetPatch:
    def test_get_patch_round_trips(self, import_db):
        batch = _mint_batch("bookservice")
        receipt = import_patches.create_patch(batch, book_record(), submitter="bookservice", uuid="u-get")
        fetched = import_patches.get_patch(int(receipt["patch_id"]))

        assert fetched is not None
        assert fetched["patch_id"] == receipt["patch_id"]
        assert fetched["status"] == "needs_review"
        assert fetched["uuid"] == "u-get"
        assert fetched["submitter"] == "bookservice"
        assert fetched["project"] == "bookservice-default"

    def test_get_missing_patch_is_none(self, import_db):
        assert import_patches.get_patch(999999) is None

    def test_applied_patch_surfaces_ol_key(self, import_db):
        batch = _mint_batch("bookservice")
        receipt = import_patches.create_patch(batch, book_record(), submitter="bookservice", uuid="u-applied")
        import_db.update("import_item", where="id=$id", vars={"id": int(receipt["patch_id"])}, status="created", ol_key="/books/OL1M")

        fetched = import_patches.get_patch(int(receipt["patch_id"]))
        assert fetched["status"] == "created"
        assert fetched["ol_key"] == "/books/OL1M"


class TestListPatches:
    def _seed(self, import_db):
        batch_a = _mint_batch("alice")
        batch_b = _mint_batch("bob")
        import_patches.create_patch(batch_a, book_record(), submitter="alice", uuid="a1")
        import_patches.create_patch(batch_a, book_record(), submitter="alice", uuid="a2")
        import_patches.create_patch(batch_b, book_record(), submitter="bob", uuid="b1")

    def test_list_is_scoped_to_submitter(self, import_db):
        self._seed(import_db)
        total, patches = import_patches.list_patches("alice")
        assert total == 2
        assert {p["uuid"] for p in patches} == {"a1", "a2"}

    def test_scope_all_widens_listing(self, import_db):
        self._seed(import_db)
        total, patches = import_patches.list_patches("alice", scope_all=True)
        assert total == 3
        assert {p["uuid"] for p in patches} == {"a1", "a2", "b1"}

    def test_status_filter(self, import_db):
        self._seed(import_db)
        # Approve one of alice's patches.
        alice_a1 = import_patches.list_patches("alice")[1]
        target = next(p for p in alice_a1 if p["uuid"] == "a1")
        import_db.update("import_item", where="id=$id", vars={"id": int(target["patch_id"])}, status="pending")

        total_review, _ = import_patches.list_patches("alice", status="needs_review")
        total_pending, pending = import_patches.list_patches("alice", status="pending")
        assert total_review == 1
        assert total_pending == 1
        assert pending[0]["uuid"] == "a1"

    def test_newest_first(self, import_db):
        self._seed(import_db)
        _, patches = import_patches.list_patches("alice")
        # a2 was inserted after a1, so it has the higher id and comes first.
        assert patches[0]["uuid"] == "a2"

    def test_uuid_filter(self, import_db):
        self._seed(import_db)
        total, patches = import_patches.list_patches("alice", uuid="a1")
        assert total == 1
        assert patches[0]["uuid"] == "a1"
        # The uuid filter respects the submitter scope: bob's "b1" is invisible to alice.
        total_other, _ = import_patches.list_patches("alice", uuid="b1")
        assert total_other == 0
