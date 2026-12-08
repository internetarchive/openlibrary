"""End-to-end proof of the default-project routing swap in ``resolve_batch`` (#14961).

Runs against real postgres (``pg_db``), where the sync ``db`` handle (P1's
``create_patch``) and the async pool (the routing model) point at the SAME
database -- exactly as in production. The async routing mints the Batch; the sync
``create_patch`` lands items in it. Proves the bug fix: same-cycle submits join
the SAME Batch instead of minting one per submit.

``import_batch`` / ``import_item`` live in the infobase schema (not the
``core/schema.sql`` that ``pg_db`` loads), so they are created inline here, with
the additive ``import_batch.project_id`` column from this workstream.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
import web

from openlibrary.core import async_db, import_patches
from openlibrary.core import db as core_db
from openlibrary.core.async_db import execute as async_execute
from openlibrary.core.async_db import fetch_val
from openlibrary.core.import_projects import ImportProjects
from openlibrary.core.imports import Batch
from openlibrary.utils.async_utils import async_bridge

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
async def import_pg(pg_db, monkeypatch):
    """``pg_db`` plus import_batch / import_item, with BOTH the sync web.py ``db``
    (P1's ``create_patch`` / ``submit_patches``) and the async pool (the routing
    model) pointed at the SAME database -- exactly as in production.

    The sync handle is a fresh ``web.database`` on the test's ephemeral db (the same
    pattern as ``test_imports_refresh.pg_import_db``). A process-wide ``get_db`` whose
    connection has been closed would still serve a bare ``.query`` (web.py reconnects)
    but not ``transaction()``, which reuses the live ctx connection -- so the sync
    handle must be established here.

    ``resolve_batch`` reaches the async model through ``async_bridge`` (a separate
    persistent loop with its own pool), which ``pg_db`` -- scoped to the test loop --
    does not close. Shut it down here so the bridge pool does not outlive this test's
    ephemeral database (otherwise: "Task was destroyed but it is pending").
    """
    oldb = web.database(**web.config.db_parameters)
    monkeypatch.setattr(core_db, "get_db", lambda: oldb)
    for ddl in (_IMPORT_BATCH_DDL, _IMPORT_ITEM_DDL):
        oldb.query(ddl)
    yield pg_db
    oldb.ctx.db.close()
    async_bridge.run(async_db.close_pool())


def _book_record(title: str = "The Wind in the Willows") -> dict:
    return {
        "title": title,
        "source_records": ["bookservice:9781234567897"],
        "authors": [{"name": "Kenneth Grahame"}],
    }


@pytest.mark.integration
class TestResolveBatchSwap:
    @pytest.mark.asyncio
    async def test_same_cycle_submits_join_the_same_batch(self, import_pg):
        batch_1, project_1 = import_patches.resolve_batch("bookservice")
        batch_2, project_2 = import_patches.resolve_batch("bookservice")

        assert batch_1.id == batch_2.id  # the bug fix: NOT a fresh Batch per submit
        assert project_1 == project_2 == "bookservice-default"

        # The account's default Project was lazy-created and points at that Batch.
        project = await ImportProjects.get_by_owner_and_name("bookservice", "default")
        assert project is not None
        assert project.current_batch_id == batch_1.id

    @pytest.mark.asyncio
    async def test_routing_lazy_creates_exactly_one_default_project(self, import_pg):
        # No project pre-seeded: first submit creates it, second reuses it.
        assert await ImportProjects.select_by_owner("bookservice") == []
        import_patches.resolve_batch("bookservice")
        import_patches.resolve_batch("bookservice")
        projects = await ImportProjects.select_by_owner("bookservice")
        assert len(projects) == 1
        assert projects[0].name == "default"

    @pytest.mark.asyncio
    async def test_next_cycle_opens_a_new_batch(self, import_pg):
        batch_1, _ = import_patches.resolve_batch("bookservice")
        project = await ImportProjects.get_by_owner_and_name("bookservice", "default")
        assert project is not None

        # Age the cycle past its window.
        await async_execute(
            "UPDATE import_projects SET current_cycle_started ="
            " (current_timestamp at time zone 'utc') - make_interval(secs => batch_cycle_seconds + 1)"
            " WHERE id = %(id)s",
            {"id": project.id},
        )

        batch_2, _ = import_patches.resolve_batch("bookservice")
        assert batch_2.id != batch_1.id

        # Both batches are enumerable as the project's history via the reverse link.
        history = await ImportProjects.select_batches_by_project(project.id)
        assert {b["id"] for b in history} == {batch_1.id, batch_2.id}

    @pytest.mark.asyncio
    async def test_different_accounts_do_not_share_a_batch(self, import_pg):
        alice_batch, _ = import_patches.resolve_batch("alice")
        bob_batch, _ = import_patches.resolve_batch("bob")
        assert alice_batch.id != bob_batch.id

    @pytest.mark.asyncio
    async def test_sync_create_patch_lands_items_in_the_routed_batch(self, import_pg):
        # The async-minted Batch is usable by P1's sync create_patch: both hit the
        # same postgres, so items land in the routed Batch as needs_review.
        batch, _ = import_patches.resolve_batch("bookservice")
        receipt = import_patches.create_patch(batch, _book_record(), submitter="bookservice", uuid="u-1")
        assert receipt["batch_id"] == batch.id
        assert receipt["status"] == "needs_review"

        # A second same-cycle submit lands in the SAME batch.
        batch2, _ = import_patches.resolve_batch("bookservice")
        assert batch2.id == batch.id
        import_patches.create_patch(batch2, _book_record("A Second Title"), submitter="bookservice", uuid="u-2")

        project = await ImportProjects.get_by_owner_and_name("bookservice", "default")
        assert project is not None
        history = await ImportProjects.select_batches_by_project(project.id)
        assert len(history) == 1  # exactly one batch for the project's current cycle

        items = await fetch_val(
            "SELECT count(*) FROM import_item WHERE batch_id = %(batch_id)s",
            {"batch_id": batch.id},
        )
        assert items == 2  # both patches landed in the one routed batch


@pytest.mark.integration
class TestSubmitPatchesTransaction:
    """``submit_patches``'s transaction contract against real postgres (#14961 swap).

    Patch atomicity is **sacred**: a mid-submit failure rolls back ALL ``import_item``
    rows, so a partial submit never leaves orphan Patches. Batch rollback is weaker *by
    design*: the async routing commits the Batch mint on a separate connection before
    the sync submit transaction, so on the MINT path a failed submit leaves one empty,
    self-healing Batch. The reuse path orphans nothing. See
    ``import_patches.submit_patches``/``resolve_batch`` and issue #14961.
    """

    @pytest.mark.asyncio
    async def test_happy_path_commits_all_patches_in_one_routed_batch(self, import_pg):
        receipts = import_patches.submit_patches("bookservice", [(_book_record("one"), "u1"), (_book_record("two"), "u2")])
        assert len(receipts) == 2
        assert all(r["status"] == "needs_review" for r in receipts)
        assert all(r["project"] == "bookservice-default" for r in receipts)
        assert len({r["batch_id"] for r in receipts}) == 1  # both land in the one routed Batch

        assert await fetch_val("SELECT count(*) FROM import_batch", {}) == 1
        assert await fetch_val("SELECT count(*) FROM import_item", {}) == 2

    @pytest.mark.asyncio
    async def test_write_failure_rolls_back_all_patches_benign_orphan_batch(self, import_pg, monkeypatch):
        """Mid-submit failure: ALL Patches roll back (sacred); the mint-path Batch is a benign orphan.

        ``import_item == 0`` is the **sacred** guarantee -- the orphan-Patch bug stays
        closed. ``import_batch == 1`` is the accepted post-swap edge: the async
        ``FOR UPDATE`` routing committed the Batch *before* the sync transaction, which
        cannot roll it back. The orphan holds no items, so the Courier applies nothing
        and the admin review queue (#14993) never counts it; the Project still points at
        it, so the next same-cycle submit reuses it (self-healing).
        """
        real_create = import_patches.create_patch
        calls = {"n": 0}

        def flaky_create(batch, record, submitter, uuid=None):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("write blew up on row 2")
            return real_create(batch, record, submitter=submitter, uuid=uuid)

        monkeypatch.setattr(import_patches, "create_patch", flaky_create)

        with pytest.raises(RuntimeError):
            import_patches.submit_patches("bookservice", [(_book_record("one"), "u1"), (_book_record("two"), "u2")])

        # SACRED: no Patch survives a partial submit (row 1 rolled back with everything).
        assert await fetch_val("SELECT count(*) FROM import_item", {}) == 0

        # Accepted edge: the mint-path Batch persists (async-committed before the sync txn),
        # and the Project still points at it so the next same-cycle submit reuses it.
        assert await fetch_val("SELECT count(*) FROM import_batch", {}) == 1
        project = await ImportProjects.get_by_owner_and_name("bookservice", "default")
        assert project is not None
        assert project.current_batch_id is not None

    @pytest.mark.asyncio
    async def test_orphan_batch_is_benign_not_applyable_and_not_counted(self, import_pg, monkeypatch):
        """The orphan empty Batch applies nothing and is absent from the review queue.

        Proves the weakened batch-rollback guarantee is harmless end to end: an empty
        Batch has no ``import_item`` rows, so the Courier (which only processes items)
        has nothing to apply, and ``Batch.list_summaries(status='needs_review')`` -- the
        admin red-bubble source (#14993) -- does not list it.
        """

        def boom(batch, record, submitter, uuid=None):
            raise RuntimeError("submit failed after routing")

        monkeypatch.setattr(import_patches, "create_patch", boom)
        with pytest.raises(RuntimeError):
            import_patches.submit_patches("bookservice", [(_book_record("one"), "u1")])

        project = await ImportProjects.get_by_owner_and_name("bookservice", "default")
        assert project is not None
        orphan_id = project.current_batch_id
        assert orphan_id is not None

        # Courier applies nothing: the orphan holds no items of any status.
        assert await fetch_val("SELECT count(*) FROM import_item WHERE batch_id = %(id)s", {"id": orphan_id}) == 0

        # Red-bubble (#14993): an empty Batch is not among the needs_review batches.
        total, summaries = Batch.list_summaries(status="needs_review")
        assert total == 0
        assert orphan_id not in {s.batch_id for s in summaries}
