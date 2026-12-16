"""Queue-level dispatch tests for the Patch kinds (#13775).

``ImportItem.single_import`` dispatches each row to the apply method the policy names
and maps the outcome onto the row status. Uses an in-memory sqlite ``import_item`` (as
the other core import tests do) with ``mock_site`` for the live catalog.
"""

import json
from typing import Final

import pytest
import web

from openlibrary.core.db import get_db
from openlibrary.core.imports import ImportItem

IMPORT_ITEM_DDL: Final = """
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

IMPORT_BATCH_DDL: Final = """
CREATE TABLE IF NOT EXISTS import_batch (
    id integer primary key,
    name text,
    submitter text,
    project_id integer default null,
    submit_time timestamp
);
"""

#: batch_id the queued rows belong to: a Project-scoped Batch (project_id set), so the
#: Courier's legacy-row guard classifies them as v1 Patches rather than forcing create.
_PROJECT_BATCH_ID: Final = 1


@pytest.fixture
def queue_db():
    web.config.db_parameters = {"dbn": "sqlite", "db": ":memory:"}
    db = get_db()
    db.query("DROP TABLE IF EXISTS import_item;")
    db.query("DROP TABLE IF EXISTS import_batch;")
    db.query(IMPORT_BATCH_DDL)
    db.query(IMPORT_ITEM_DDL)
    db.insert("import_batch", seqname=False, id=_PROJECT_BATCH_ID, name="patches:test", project_id=1)
    yield db
    db.query("DROP TABLE IF EXISTS import_item;")
    db.query("DROP TABLE IF EXISTS import_batch;")


def _queue(queue_db, record, row_id=1):
    queue_db.insert("import_item", seqname=False, id=row_id, batch_id=_PROJECT_BATCH_ID, ia_id=f"patch:{row_id}", data=json.dumps(record), status="pending")
    row = queue_db.select("import_item", where="id=$row_id", vars={"row_id": row_id})[0]
    return ImportItem(row)


def _row(queue_db):
    return queue_db.select("import_item", where="id=1", vars={})[0]


@pytest.mark.usefixtures("mock_site")
class TestSingleImportDispatchesDelete:
    def test_delete_tombstones_the_record(self, queue_db, mock_site):
        mock_site.save({"key": "/works/OL1W", "type": {"key": "/type/work"}, "title": "Doomed"})
        _queue(queue_db, {"op": "delete", "keys": ["/works/OL1W"]}).single_import()

        assert mock_site.get("/works/OL1W").type.key == "/type/delete"
        row = _row(queue_db)
        assert row.status == "modified"
        assert row.ol_key == "/works/OL1W"

    def test_delete_missing_target_fails(self, queue_db, mock_site):
        _queue(queue_db, {"op": "delete", "keys": ["/works/OL404W"]}).single_import()

        row = _row(queue_db)
        assert row.status == "failed"
        assert row.error == "delete-target-missing"


@pytest.mark.usefixtures("mock_site")
class TestSingleImportDispatchesCreateTyped:
    def test_creates_the_work_authors_and_editions_linked(self, queue_db, mock_site):
        _queue(
            queue_db,
            {
                "type": {"key": "/type/work"},
                "title": "The Wind in the Willows",
                "authors": [{"type": {"key": "/type/author"}, "name": "Kenneth Grahame"}],
                "editions": [
                    {
                        "type": {"key": "/type/edition"},
                        "title": "The Wind in the Willows",
                        "publishers": ["Methuen"],
                        "source_records": ["bwb:9781234567897"],
                    }
                ],
            },
        ).single_import()

        row = _row(queue_db)
        assert row.status == "created"
        # Keys are minted deterministically by mock_site: author, then work, then edition.
        assert row.ol_key == "/works/OL1W"  # the row's ol_key is the typed root (the work)
        assert mock_site.get("/works/OL1W").authors[0]["author"]["key"] == "/authors/OL1A"
        assert mock_site.get("/authors/OL1A").name == "Kenneth Grahame"
        assert [w["key"] for w in mock_site.get("/books/OL1M").dict()["works"]] == ["/works/OL1W"]

    def test_invalid_typed_create_fails_with_no_orphan(self, queue_db, mock_site):
        # An edition root without `works` is schema-invalid; nothing is written.
        _queue(queue_db, {"type": {"key": "/type/edition"}, "title": "T", "source_records": ["bwb:1"]}).single_import()

        row = _row(queue_db)
        assert row.status == "failed"
        assert row.error == "create-typed-invalid"
        assert mock_site.get("/works/OL1W") is None
        assert mock_site.get("/books/OL1M") is None


@pytest.mark.usefixtures("mock_site")
class TestSingleImportDispatchesPublicCreate:
    def test_untyped_book_record_routes_through_add_book(self, queue_db, mock_site):
        # The public path is untouched: an untyped book record still imports via add_book.load.
        _queue(
            queue_db,
            {
                "title": "A Public Book",
                "source_records": ["ia:apublicbook00xxxx"],
                "authors": [{"name": "Public Author"}],
                "publishers": ["Methuen"],
                "publish_date": "1908",
            },
        ).single_import()

        row = _row(queue_db)
        assert row.status == "created"
        assert row.ol_key.startswith("/books/")
        assert mock_site.get(row.ol_key).type.key == "/type/edition"

    def test_unknown_op_fails(self, queue_db, mock_site):
        _queue(queue_db, {"op": "frobnicate", "title": "T"}).single_import()

        row = _row(queue_db)
        assert row.status == "failed"
        assert row.error == "unsupported-kind"
