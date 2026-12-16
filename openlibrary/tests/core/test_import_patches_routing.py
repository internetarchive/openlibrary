"""End-to-end proof of default-project routing and the ``submit_patches`` transaction
contract against real postgres (#14961), on the fully-async pool.

The async routing mints the Batch and ``create_patch`` lands items in it, all on one
connection. Proves the bug fix (same-cycle submits join the SAME Batch) and the
atomicity contract (a mid-submit failure rolls the WHOLE submit back -- no orphan Batch).

``import_batch`` / ``import_item`` live in the infobase schema (not the
``core/schema.sql`` that ``pg_db`` loads), so they are created inline, with the
additive ``import_batch.project_id`` column from this workstream.
"""

from __future__ import annotations

import json

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from openlibrary.core.async_db import connection, fetch_val
from openlibrary.core.async_db import execute as async_execute
from openlibrary.core.imports import patches as import_patches
from openlibrary.core.imports.projects import ImportProjects
from openlibrary.fastapi.imports.errors import ImportsProblem, imports_problem_handler
from openlibrary.fastapi.imports.patches import ImportAccount, require_import_account
from openlibrary.fastapi.imports.patches import router as patches_router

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
    """``pg_db`` plus the inline import_batch / import_item tables (``pg_db`` closes the pool)."""
    await async_execute(_IMPORT_BATCH_DDL)
    await async_execute(_IMPORT_ITEM_DDL)
    return pg_db


def _book_record(title: str = "The Wind in the Willows") -> dict:
    return {
        "title": title,
        "source_records": ["bookservice:9781234567897"],
        "authors": [{"name": "Kenneth Grahame"}],
    }


def _complete_record(title: str = "The Wind in the Willows") -> dict:
    """A record that passes the endpoint's up-front import_validator gate."""
    return {**_book_record(title), "publishers": ["Methuen"], "publish_date": "1908"}


@pytest.mark.integration
class TestResolveBatchSwap:
    @pytest.mark.asyncio
    async def test_same_cycle_submits_join_the_same_batch(self, import_pg):
        batch_1, _pid_1, project_1 = await import_patches.resolve_batch("bookservice")
        batch_2, _pid_2, project_2 = await import_patches.resolve_batch("bookservice")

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
        await import_patches.resolve_batch("bookservice")
        await import_patches.resolve_batch("bookservice")
        projects = await ImportProjects.select_by_owner("bookservice")
        assert len(projects) == 1
        assert projects[0].name == "default"

    @pytest.mark.asyncio
    async def test_next_cycle_opens_a_new_batch(self, import_pg):
        batch_1, _pid, _ = await import_patches.resolve_batch("bookservice")
        project = await ImportProjects.get_by_owner_and_name("bookservice", "default")
        assert project is not None

        # Age the cycle past its window.
        await async_execute(
            "UPDATE import_projects SET current_cycle_started ="
            " (current_timestamp at time zone 'utc') - make_interval(secs => batch_cycle_seconds + 1)"
            " WHERE id = %(id)s",
            {"id": project.id},
        )

        batch_2, _pid, _ = await import_patches.resolve_batch("bookservice")
        assert batch_2.id != batch_1.id

        # Both batches are enumerable as the project's history via the reverse link.
        history = await ImportProjects.select_batches_by_project(project.id)
        assert {b["id"] for b in history} == {batch_1.id, batch_2.id}

    @pytest.mark.asyncio
    async def test_different_accounts_do_not_share_a_batch(self, import_pg):
        alice_batch, _pid_a, _ = await import_patches.resolve_batch("alice")
        bob_batch, _pid_b, _ = await import_patches.resolve_batch("bob")
        assert alice_batch.id != bob_batch.id

    @pytest.mark.asyncio
    async def test_create_patch_lands_items_in_the_routed_batch(self, import_pg):
        batch, _pid, _ = await import_patches.resolve_batch("bookservice")
        async with connection() as conn:
            receipt = await import_patches.create_patch(conn, batch, _book_record(), submitter="bookservice", uuid="u-1")
        assert receipt["batch_id"] == batch.id
        assert receipt["status"] == "needs_review"

        # A second same-cycle submit lands in the SAME batch.
        batch2, _pid2, _ = await import_patches.resolve_batch("bookservice")
        assert batch2.id == batch.id
        async with connection() as conn:
            await import_patches.create_patch(conn, batch2, _book_record("A Second Title"), submitter="bookservice", uuid="u-2")

        project = await ImportProjects.get_by_owner_and_name("bookservice", "default")
        assert project is not None
        history = await ImportProjects.select_batches_by_project(project.id)
        assert len(history) == 1  # exactly one batch for the project's current cycle

        items = await fetch_val("SELECT count(*) FROM import_item WHERE batch_id = %(batch_id)s", {"batch_id": batch.id})
        assert items == 2  # both patches landed in the one routed batch


@pytest.mark.integration
class TestSubmitPatchesTransaction:
    """``submit_patches``'s one-transaction, all-or-nothing contract against real postgres."""

    @pytest.mark.asyncio
    async def test_happy_path_commits_all_patches_in_one_routed_batch(self, import_pg):
        receipts = await import_patches.submit_patches("bookservice", [(_book_record("one"), "u1", "needs_review"), (_book_record("two"), "u2", "needs_review")])
        assert len(receipts) == 2
        assert all(r["status"] == "needs_review" for r in receipts)
        assert all(r["project"] == "bookservice-default" for r in receipts)
        assert len({r["batch_id"] for r in receipts}) == 1  # both land in the one routed Batch

        assert await fetch_val("SELECT count(*) FROM import_batch", {}) == 1
        assert await fetch_val("SELECT count(*) FROM import_item", {}) == 2

    @pytest.mark.asyncio
    async def test_write_failure_rolls_the_whole_submit_back_no_orphan(self, import_pg, monkeypatch):
        """A mid-submit failure rolls back EVERYTHING in the one transaction: no
        ``import_item``, no ``import_batch``, and -- on a first submit -- not even the
        lazily-created default Project. The orphan Batch is gone.
        """
        real_create = import_patches.create_patch
        calls = {"n": 0}

        async def flaky_create(conn, batch, record, submitter, uuid=None, status="needs_review", **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("write blew up on row 2")
            return await real_create(conn, batch, record, submitter=submitter, uuid=uuid, status=status, **kwargs)

        monkeypatch.setattr(import_patches, "create_patch", flaky_create)

        with pytest.raises(RuntimeError):
            await import_patches.submit_patches("bookservice", [(_book_record("one"), "u1", "needs_review"), (_book_record("two"), "u2", "needs_review")])

        # All-or-nothing: no Patch AND no Batch survives the partial submit.
        assert await fetch_val("SELECT count(*) FROM import_item", {}) == 0
        assert await fetch_val("SELECT count(*) FROM import_batch", {}) == 0
        # The default Project was created in the same rolled-back transaction, so it's gone too.
        assert await ImportProjects.get_by_owner_and_name("bookservice", "default") is None


@pytest.mark.integration
class TestSubmitPatchesEndpoint:
    """The real ``POST /api/import/patches`` path end-to-end against pg (no service mock).

    Drives the endpoint on the test's own event loop via ASGITransport, so the async
    pool binds to ``pg_db`` -- covering parse -> threadpool validate -> ``await submit``.
    """

    @staticmethod
    def _app() -> FastAPI:
        app = FastAPI()
        app.include_router(patches_router)
        app.add_exception_handler(ImportsProblem, imports_problem_handler)
        app.dependency_overrides[require_import_account] = lambda: ImportAccount(username="bookservice", is_privileged=False)
        return app

    @pytest.mark.asyncio
    async def test_post_routes_to_a_batch_and_lands_a_patch(self, import_pg):
        app = self._app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            resp = await client.post("/api/import/patches", json={"patch": _complete_record(), "uuid": "u-1"})

        assert resp.status_code == 201
        receipt = resp.json()
        assert receipt["status"] == "needs_review"
        assert receipt["project"] == "bookservice-default"
        assert await fetch_val("SELECT count(*) FROM import_batch", {}) == 1
        assert await fetch_val("SELECT count(*) FROM import_item WHERE batch_id = %(b)s", {"b": receipt["batch_id"]}) == 1

    @staticmethod
    def _alpha_app() -> FastAPI:
        app = FastAPI()
        app.include_router(patches_router)
        app.add_exception_handler(ImportsProblem, imports_problem_handler)
        app.dependency_overrides[require_import_account] = lambda: ImportAccount(username="bookservice", is_privileged=False, is_alpha=True)
        return app

    @pytest.mark.asyncio
    async def test_post_typed_create_lands_needs_review_with_the_envelope(self, import_pg):
        patch = {
            "op": "create",
            "type": {"key": "/type/work"},
            "title": "The Wind in the Willows",
            "authors": [{"type": {"key": "/type/author"}, "name": "Kenneth Grahame"}],
            "editions": [
                {"type": {"key": "/type/edition"}, "title": "The Wind in the Willows", "publishers": ["Methuen"], "source_records": ["bwb:9781234567897"]}
            ],
        }
        app = self._alpha_app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            resp = await client.post("/api/import/patches", json={"patch": patch, "uuid": "typed-1"})

        assert resp.status_code == 201
        receipt = resp.json()
        assert receipt["status"] == "needs_review"  # alpha-gated kind is always held for review
        # The stored row carries the full typed envelope for the Courier to apply later.
        stored = await fetch_val("SELECT data FROM import_item WHERE ia_id = %(u)s", {"u": "typed-1"})
        assert json.loads(stored) == patch

    @pytest.mark.asyncio
    async def test_mid_submit_failure_leaves_zero_batch_and_zero_item(self, import_pg, monkeypatch):
        real_create = import_patches.create_patch
        calls = {"n": 0}

        async def flaky_create(conn, batch, record, submitter, uuid=None, status="needs_review", **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("write blew up on row 2")
            return await real_create(conn, batch, record, submitter=submitter, uuid=uuid, status=status, **kwargs)

        monkeypatch.setattr(import_patches, "create_patch", flaky_create)

        app = self._app()
        body = "\n".join(json.dumps({"patch": _complete_record(t), "uuid": u}) for t, u in [("one", "u1"), ("two", "u2")])
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            resp = await client.post("/api/import/patches", content=body, headers={"content-type": "application/x-ndjson"})

        assert resp.status_code == 500
        # The orphan Batch is gone: the whole submit rolled back.
        assert await fetch_val("SELECT count(*) FROM import_item", {}) == 0
        assert await fetch_val("SELECT count(*) FROM import_batch", {}) == 0
