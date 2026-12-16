"""End-to-end pipeline proof for every Patch kind (#14958 / #13775).

Each case runs the WHOLE pipeline, not a mock of it: the patch is submitted through the
real ``POST /api/import/patches`` endpoint against real postgres, so it lands in the real
``import_item``/``import_batch`` tables with default-project + batch-cycle routing; the
exact envelope is then read back and applied through the REAL Courier path
(``ImportItem.single_import`` → the policy-driven dispatch → the typed-create engine /
add_book), and the resulting Catalog records, row status and receipt are asserted exactly.

The Catalog is the in-memory infobase (``mock_site``) that ``openlibrary.catalog.add_book``
is itself tested against — a real implementation of save_many/new_key/matching, not a stub
of the import behaviour. The async queue (postgres) and the sync Catalog use separate
datastores, so the stored envelope is threaded from one to the other, exactly as the
Courier reads a queued row and then applies it.
"""

from __future__ import annotations

import json
from typing import Final

import httpx
import pytest
import pytest_asyncio
import web
from fastapi import FastAPI

from openlibrary.catalog.add_book import load
from openlibrary.core.async_db import execute as async_execute
from openlibrary.core.async_db import fetch_val
from openlibrary.core.db import get_db
from openlibrary.core.imports import IMPORT_ITEM_STATUSES, ImportItem
from openlibrary.core.imports import typed_creates as tc
from openlibrary.core.imports.queue import TYPED_CREATE_ROW_STATUS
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

_SQLITE_IMPORT_ITEM_DDL: Final = """
CREATE TABLE IF NOT EXISTS import_item (
    id serial primary key,
    batch_id integer,
    added_time timestamp,
    import_time timestamp,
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

_SQLITE_IMPORT_BATCH_DDL: Final = """
CREATE TABLE IF NOT EXISTS import_batch (
    id serial primary key,
    name text,
    submitter text,
    project_id integer default null,
    submit_time timestamp
);
"""

#: batch_id the apply fixture routes its rows through: a Project-scoped Batch, so the
#: Courier's legacy-row guard classifies them as v1 Patches (not forced to create).
_PROJECT_BATCH_ID: Final = 1


@pytest_asyncio.fixture
async def import_pg(pg_db):
    """``pg_db`` plus the inline import_batch / import_item tables (``pg_db`` closes the pool)."""
    await async_execute(_IMPORT_BATCH_DDL)
    await async_execute(_IMPORT_ITEM_DDL)
    return pg_db


@pytest.fixture
def apply_db():
    """The sync ``import_item``/``import_batch`` the Courier reads/writes when applying a queued row.

    Seeds one Project-scoped Batch (``project_id`` set) that ``_apply`` routes rows
    through, so the Courier's legacy-row guard treats them as v1 Patches.
    """
    web.config.db_parameters = {"dbn": "sqlite", "db": ":memory:"}
    db = get_db()
    db.query("DROP TABLE IF EXISTS import_item;")
    db.query("DROP TABLE IF EXISTS import_batch;")
    db.query(_SQLITE_IMPORT_BATCH_DDL)
    db.query(_SQLITE_IMPORT_ITEM_DDL)
    db.insert("import_batch", seqname=False, id=_PROJECT_BATCH_ID, name="patches:test", project_id=1)
    yield db
    db.query("DROP TABLE IF EXISTS import_item;")
    db.query("DROP TABLE IF EXISTS import_batch;")


def _app(*, alpha: bool = False) -> FastAPI:
    app = FastAPI()
    app.include_router(patches_router)
    app.add_exception_handler(ImportsProblem, imports_problem_handler)
    app.dependency_overrides[require_import_account] = lambda: ImportAccount(username="bookservice", is_privileged=False, is_alpha=alpha)
    return app


async def _submit(patch: dict, uuid: str, *, alpha: bool) -> dict:
    """Submit one patch through the real endpoint; return the exact stored envelope."""
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(alpha=alpha)), base_url="http://testserver") as client:
        resp = await client.post("/api/import/patches", json={"patch": patch, "uuid": uuid})
    assert resp.status_code == 201, resp.text
    assert resp.json()["status"] == "needs_review"
    stored = await fetch_val("SELECT data FROM import_item WHERE ia_id = %(u)s", {"u": uuid})
    envelope = json.loads(stored)
    assert envelope == patch  # the full envelope round-tripped through the real table
    return envelope


def _apply(apply_db, envelope: dict, row_id: int = 1) -> web.Storage:
    """Apply a queued envelope through the REAL Courier path; return the updated row."""
    apply_db.insert("import_item", seqname=False, id=row_id, batch_id=_PROJECT_BATCH_ID, ia_id=f"patch:{row_id}", data=json.dumps(envelope), status="pending")
    ImportItem(apply_db.select("import_item", where="id=$row_id", vars={"row_id": row_id})[0]).single_import()
    return apply_db.select("import_item", where="id=$row_id", vars={"row_id": row_id})[0]


@pytest.mark.integration
@pytest.mark.usefixtures("mock_site")
class TestTypedCreateEndToEnd:
    @pytest.mark.asyncio
    async def test_work_rooted_create(self, import_pg, apply_db, mock_site):
        patch = {
            "op": "create",
            "type": {"key": "/type/work"},
            "title": "The Wind in the Willows",
            "subjects": ["Animals"],
            "authors": [{"type": {"key": "/type/author"}, "name": "Kenneth Grahame"}],
            "editions": [
                {"type": {"key": "/type/edition"}, "title": "The Wind in the Willows", "publishers": ["Methuen"], "source_records": ["bwb:9781234567897"]}
            ],
        }
        envelope = await _submit(patch, "work-1", alpha=True)

        # Receipt (dry run) names every node and its status.
        receipt = tc.apply_typed_create(envelope, save=False).receipt()
        assert {e["type"] for e in receipt["created"]} == {"/type/work", "/type/edition", "/type/author"}

        row = _apply(apply_db, envelope)
        assert row.status == "created"
        assert row.ol_key == "/works/OL1W"
        work = mock_site.get("/works/OL1W")
        assert work["title"] == "The Wind in the Willows"
        assert work["authors"][0]["type"]["key"] == "/type/author_role"
        assert work["authors"][0]["author"]["key"] == "/authors/OL1A"
        assert mock_site.get("/authors/OL1A")["name"] == "Kenneth Grahame"
        edition = mock_site.get("/books/OL1M")
        assert [w["key"] for w in edition["works"]] == ["/works/OL1W"]
        assert edition["source_records"] == ["bwb:9781234567897"]

    @pytest.mark.asyncio
    async def test_author_rooted_create(self, import_pg, apply_db, mock_site):
        patch = {
            "op": "create",
            "type": {"key": "/type/author"},
            "name": "Solo Author",
            "works": [{"type": {"key": "/type/work"}, "title": "First Solo Work"}],
        }
        envelope = await _submit(patch, "author-1", alpha=True)

        row = _apply(apply_db, envelope)
        assert row.status == "created"
        assert row.ol_key == "/authors/OL1A"
        work = mock_site.get("/works/OL1W")
        assert work["title"] == "First Solo Work"
        assert work["authors"][0]["author"]["key"] == "/authors/OL1A"

    @pytest.mark.asyncio
    async def test_edition_rooted_create(self, import_pg, apply_db, mock_site):
        patch = {
            "op": "create",
            "type": {"key": "/type/edition"},
            "title": "Edition Rooted",
            "source_records": ["bwb:2222222222222"],
            "works": [{"type": {"key": "/type/work"}, "title": "Edition Rooted"}],
        }
        envelope = await _submit(patch, "edition-1", alpha=True)

        row = _apply(apply_db, envelope)
        assert row.status == "created"
        assert row.ol_key.startswith("/books/")
        edition = mock_site.get(row.ol_key)
        assert [w["key"] for w in edition["works"]] == ["/works/OL1W"]
        assert mock_site.get("/works/OL1W")["title"] == "Edition Rooted"

    @pytest.mark.asyncio
    async def test_create_matches_an_existing_author_not_duplicated(self, import_pg, apply_db, mock_site):
        load({"title": "Seed", "source_records": ["ia:seed00xxxx"], "authors": [{"name": "Dup Author"}]})
        seeded_author = mock_site.get("/authors/OL1A")
        assert seeded_author["name"] == "Dup Author"

        patch = {"op": "create", "type": {"key": "/type/author"}, "name": "Dup Author"}
        envelope = await _submit(patch, "match-1", alpha=True)

        assert tc.apply_typed_create(envelope, save=False).root.status == "matched"
        row = _apply(apply_db, envelope)
        # The engine's "matched" node outcome maps to the canonical "found" row status;
        # an outside-vocabulary value here is defect #1 (list_summaries would 500 on it).
        assert row.status == "found"
        assert row.status in IMPORT_ITEM_STATUSES
        assert row.ol_key == "/authors/OL1A"  # linked to the seeded author, not a new one
        assert mock_site.get("/authors/OL2A") is None  # no duplicate minted

    @pytest.mark.asyncio
    async def test_matched_work_gains_new_subjects(self, import_pg, apply_db, mock_site):
        load(
            {
                "title": "Merge Target",
                "source_records": ["ia:mergetarget00xxxx"],
                "authors": [{"name": "Merge Author"}],
                "subjects": ["Existing Subject"],
            }
        )
        patch = {
            "op": "create",
            "type": {"key": "/type/work"},
            "title": "Merge Target",
            "subjects": ["Existing Subject", "Fresh Subject"],
            "authors": [{"type": {"key": "/type/author"}, "name": "Merge Author"}],
        }
        envelope = await _submit(patch, "merge-1", alpha=True)

        row = _apply(apply_db, envelope)
        assert row.status == "modified"
        work = mock_site.get(row.ol_key)
        assert "Fresh Subject" in work["subjects"]
        assert work["subjects"].count("Existing Subject") == 1


@pytest.mark.integration
@pytest.mark.usefixtures("mock_site")
class TestPublicBookRecordEndToEnd:
    @pytest.mark.asyncio
    async def test_untyped_book_record_still_routes_through_add_book(self, import_pg, apply_db, mock_site):
        # The public path is untouched: an untyped book record imports via add_book.load.
        patch = {
            "title": "A Public Book",
            "source_records": ["bookservice:9781111111111"],
            "authors": [{"name": "Public Author"}],
            "publishers": ["Methuen"],
            "publish_date": "1908",
        }
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app()), base_url="http://testserver") as client:
            resp = await client.post("/api/import/patches", json={"patch": patch, "uuid": "book-1"})
        assert resp.status_code == 201
        envelope = json.loads(await fetch_val("SELECT data FROM import_item WHERE ia_id = %(u)s", {"u": "book-1"}))

        row = _apply(apply_db, envelope)
        assert row.status == "created"
        assert row.ol_key.startswith("/books/")
        edition = mock_site.get(row.ol_key)
        assert edition.type.key == "/type/edition"
        assert edition["title"] == "A Public Book"


@pytest.mark.integration
@pytest.mark.usefixtures("mock_site")
class TestEditEndToEnd:
    def _seed_work(self, mock_site, subjects=("Old",)):
        load(
            {
                "title": "Editable",
                "source_records": ["ia:editable00xxxx"],
                "authors": [{"name": "Edit Author"}],
                "subjects": list(subjects),
            }
        )
        return mock_site.get("/works/OL1W")

    @pytest.mark.asyncio
    async def test_set_and_add_apply_by_key(self, import_pg, apply_db, mock_site):
        work = self._seed_work(mock_site)
        patch = {"work": "/works/OL1W", "based_on": work["revision"], "set": {"title": "Edited Title"}, "add": {"subjects": ["New"]}}
        envelope = await _submit(patch, "edit-set-add", alpha=True)

        row = _apply(apply_db, envelope)
        assert row.status == "modified"
        edited = mock_site.get("/works/OL1W")
        assert edited["title"] == "Edited Title"
        assert "New" in edited["subjects"]

    @pytest.mark.asyncio
    async def test_remove_drops_a_list_value(self, import_pg, apply_db, mock_site):
        self._seed_work(mock_site, subjects=["Old", "Keep"])
        patch = {"work": "/works/OL1W", "remove": {"subjects": ["Old"]}}
        envelope = await _submit(patch, "edit-remove", alpha=True)

        row = _apply(apply_db, envelope)
        assert row.status == "modified"
        subjects = mock_site.get("/works/OL1W")["subjects"]
        assert "Old" not in subjects
        assert "Keep" in subjects

    @pytest.mark.asyncio
    async def test_unset_clears_a_field(self, import_pg, apply_db, mock_site):
        work = self._seed_work(mock_site)
        # Set a subtitle first (a separate submit) so there is something to unset.
        await _submit({"work": "/works/OL1W", "based_on": work["revision"], "set": {"subtitle": "temp"}}, "edit-set-sub", alpha=True)
        _apply(apply_db, {"work": "/works/OL1W", "based_on": work["revision"], "set": {"subtitle": "temp"}}, row_id=9)
        with_sub = mock_site.get("/works/OL1W")
        assert with_sub["subtitle"] == "temp"

        unset_patch = {"work": "/works/OL1W", "based_on": with_sub["revision"], "unset": {"subtitle": True}}
        envelope = await _submit(unset_patch, "edit-unset", alpha=True)
        row = _apply(apply_db, envelope, row_id=10)
        assert row.status == "modified"
        assert "subtitle" not in mock_site.get("/works/OL1W")

    @pytest.mark.asyncio
    async def test_author_and_edition_edits_apply_by_key(self, import_pg, apply_db, mock_site):
        self._seed_work(mock_site)
        author_patch = {"author": "/authors/OL1A", "based_on": mock_site.get("/authors/OL1A")["revision"], "set": {"birth_date": "1859"}}
        edition_patch = {"edition": "/books/OL1M", "based_on": mock_site.get("/books/OL1M")["revision"], "set": {"publish_date": "1920"}}
        await _submit(author_patch, "edit-author", alpha=True)
        await _submit(edition_patch, "edit-edition", alpha=True)

        assert _apply(apply_db, author_patch, row_id=1).status == "modified"
        assert _apply(apply_db, edition_patch, row_id=2).status == "modified"
        assert mock_site.get("/authors/OL1A")["birth_date"] == "1859"
        assert mock_site.get("/books/OL1M")["publish_date"] == "1920"

    @pytest.mark.asyncio
    async def test_stale_based_on_is_held_for_review_without_overwriting(self, import_pg, apply_db, mock_site):
        self._seed_work(mock_site)
        patch = {"work": "/works/OL1W", "based_on": 999, "set": {"title": "Stale Edit"}}  # precondition can't hold
        envelope = await _submit(patch, "edit-stale", alpha=True)

        row = _apply(apply_db, envelope)
        assert row.status == "needs_review"
        assert row.error == "version-conflict"
        assert mock_site.get("/works/OL1W")["title"] == "Editable"  # not overwritten


@pytest.mark.integration
@pytest.mark.usefixtures("mock_site")
class TestDeleteEndToEnd:
    @pytest.mark.asyncio
    async def test_delete_tombstones_the_target(self, import_pg, apply_db, mock_site):
        mock_site.save({"key": "/works/OL1W", "type": {"key": "/type/work"}, "title": "Doomed"})
        patch = {"op": "delete", "keys": ["/works/OL1W"]}
        envelope = await _submit(patch, "delete-1", alpha=True)

        row = _apply(apply_db, envelope)
        assert row.status == "modified"
        assert mock_site.get("/works/OL1W").type.key == "/type/delete"


def _complete_record(title: str = "A Public Book") -> dict:
    """A Book Record that passes the endpoint's up-front import_validator gate."""
    return {
        "title": title,
        "source_records": ["bookservice:9781111111111"],
        "authors": [{"name": "Public Author"}],
        "publishers": ["Methuen"],
        "publish_date": "1908",
    }


async def _post(patch: dict, uuid: str, *, alpha: bool = False) -> dict:
    """POST one Patch through the real endpoint; return the receipt JSON."""
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(alpha=alpha)), base_url="http://testserver") as client:
        resp = await client.post("/api/import/patches", json={"patch": patch, "uuid": uuid})
    assert resp.status_code == 201, resp.text
    return resp.json()


class TestAppliedStatusVocabulary:
    """Defect #1: the Courier must only ever persist a canonical import_item status."""

    def test_every_typed_create_outcome_maps_into_the_canonical_vocabulary(self):
        # Every status a typed-create node can carry (typed_creates.ResolvedNode).
        engine_statuses = {"created", "modified", "matched", "referenced"}
        assert engine_statuses <= set(TYPED_CREATE_ROW_STATUS)
        # A mapped status is always one list_summaries accepts (no 500 on the review queue).
        assert set(TYPED_CREATE_ROW_STATUS.values()) <= set(IMPORT_ITEM_STATUSES)


@pytest.mark.integration
@pytest.mark.usefixtures("mock_site")
class TestDeleteAtomicity:
    """Defect #2: a multi-record delete is all-or-nothing."""

    @pytest.mark.asyncio
    async def test_a_mid_delete_failure_tombstones_nothing(self, apply_db, mock_site, monkeypatch):
        mock_site.save({"key": "/works/OL1W", "type": {"key": "/type/work"}, "title": "First"})
        mock_site.save({"key": "/works/OL2W", "type": {"key": "/type/work"}, "title": "Second"})

        # The second write fails mid-operation (a permission / infobase / network error).
        real_save_doc = mock_site._save_doc

        def failing_save_doc(query, timestamp):
            if query.get("key") == "/works/OL2W":
                raise RuntimeError("infobase write failed")
            return real_save_doc(query, timestamp)

        monkeypatch.setattr(mock_site, "_save_doc", failing_save_doc)

        row = _apply(apply_db, {"op": "delete", "keys": ["/works/OL1W", "/works/OL2W"]})

        assert row.status == "failed"
        # Neither target is half-tombstoned: the whole delete rolled back.
        assert mock_site.get("/works/OL1W").type.key == "/type/work"
        assert mock_site.get("/works/OL2W").type.key == "/type/work"


@pytest.mark.integration
@pytest.mark.usefixtures("mock_site")
class TestIdempotencyAcrossBatchRotation:
    """Defect #3: a client uuid retried after the daily batch cycle must not duplicate."""

    @pytest.mark.asyncio
    async def test_same_uuid_after_rotation_is_not_duplicated(self, import_pg, mock_site):
        first = await _post(_complete_record(), "idem-1")

        # Age the Project's cycle past its window so the next submit opens a NEW batch.
        await async_execute(
            "UPDATE import_projects SET current_cycle_started ="
            " (current_timestamp at time zone 'utc') - make_interval(secs => batch_cycle_seconds + 1)"
            " WHERE owner = %(owner)s AND name = 'default'",
            {"owner": "bookservice"},
        )

        second = await _post(_complete_record(), "idem-1")

        # One Patch for the uuid despite the rotation; the retry echoes the original receipt.
        count = await fetch_val("SELECT count(*) FROM import_item WHERE ia_id = %(u)s", {"u": "idem-1"})
        assert count == 1
        assert second["patch_id"] == first["patch_id"]
        assert second["batch_id"] == first["batch_id"]


@pytest.mark.integration
@pytest.mark.usefixtures("mock_site")
class TestLegacyRowRouting:
    """Defect #4: a legacy (non-Project) queue row always routes to create."""

    @pytest.mark.asyncio
    async def test_legacy_non_project_row_never_takes_the_delete_path(self, apply_db, mock_site):
        mock_site.save({"key": "/works/OL1W", "type": {"key": "/type/work"}, "title": "Legacy Target"})
        # A legacy batch has a NULL project_id; its delete-shaped body must NOT be applied.
        apply_db.insert("import_batch", seqname=False, id=2, name="legacy", project_id=None)
        apply_db.insert(
            "import_item",
            seqname=False,
            id=50,
            batch_id=2,
            ia_id="legacy:1",
            data=json.dumps({"op": "delete", "keys": ["/works/OL1W"]}),
            status="pending",
        )
        ImportItem(apply_db.select("import_item", where="id=$id", vars={"id": 50})[0]).single_import()

        # Forced to the create path, the delete never runs: the target survives.
        assert mock_site.get("/works/OL1W").type.key == "/type/work"
