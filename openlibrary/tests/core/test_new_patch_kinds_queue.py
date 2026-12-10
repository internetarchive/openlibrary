"""Queue-level tests for the delete and create-raw Patch kinds (#13775).

``ImportItem.single_import`` dispatches a delete or create-raw row to its apply
path and maps the outcome onto the row status. Uses an in-memory sqlite
``import_item`` (as the other core import tests do) with ``mock_site`` for the
live catalog.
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


@pytest.fixture
def queue_db():
    web.config.db_parameters = {"dbn": "sqlite", "db": ":memory:"}
    db = get_db()
    db.query("DROP TABLE IF EXISTS import_item;")
    db.query(IMPORT_ITEM_DDL)
    yield db
    db.query("DROP TABLE IF EXISTS import_item;")


def _queue(queue_db, record, row_id=1):
    queue_db.insert("import_item", seqname=False, id=row_id, batch_id=1, ia_id=f"patch:{row_id}", data=json.dumps(record), status="pending")
    row = queue_db.select("import_item", where="id=$row_id", vars={"row_id": row_id})[0]
    return ImportItem(row)


@pytest.mark.usefixtures("mock_site")
class TestSingleImportDispatchesDelete:
    def test_delete_tombstones_the_record(self, queue_db, mock_site):
        mock_site.save({"key": "/works/OL1W", "type": {"key": "/type/work"}, "title": "Doomed"})
        item = _queue(queue_db, {"op": "delete", "keys": ["/works/OL1W"]})

        item.single_import()

        assert mock_site.get("/works/OL1W").type.key == "/type/delete"
        row = queue_db.select("import_item", where="id=1", vars={})[0]
        assert row.status == "modified"
        assert row.ol_key == "/works/OL1W"

    def test_delete_missing_target_fails(self, queue_db, mock_site):
        item = _queue(queue_db, {"op": "delete", "keys": ["/works/OL404W"]})

        item.single_import()

        row = queue_db.select("import_item", where="id=1", vars={})[0]
        assert row.status == "failed"
        assert row.error == "delete-target-missing"


@pytest.mark.usefixtures("mock_site")
class TestSingleImportDispatchesCreateRaw:
    def test_create_raw_author_creates_a_record(self, queue_db, mock_site):
        item = _queue(queue_db, {"op": "create-raw", "entity": "author", "record": {"name": "Kenneth Grahame"}})

        item.single_import()

        row = queue_db.select("import_item", where="id=1", vars={})[0]
        assert row.status == "created"
        assert row.ol_key
        created = mock_site.get(row.ol_key)
        assert created.type.key == "/type/author"
        assert created.name == "Kenneth Grahame"

    def test_invalid_create_raw_fails(self, queue_db, mock_site):
        item = _queue(queue_db, {"op": "create-raw", "entity": "edition", "record": {"title": "T"}})  # missing works

        item.single_import()

        row = queue_db.select("import_item", where="id=1", vars={})[0]
        assert row.status == "failed"
        assert row.error == "create-raw-invalid"


@pytest.mark.usefixtures("mock_site")
class TestSingleImportDispatchesCreateRelational:
    def test_creates_the_work_authors_and_editions_linked(self, queue_db, mock_site):
        item = _queue(
            queue_db,
            {
                "op": "create-relational",
                "work": {"title": "The Wind in the Willows"},
                "authors": [{"name": "Kenneth Grahame"}],
                "editions": [{"title": "The Wind in the Willows", "publishers": ["Methuen"]}],
            },
        )

        item.single_import()

        row = queue_db.select("import_item", where="id=1", vars={})[0]
        assert row.status == "created"
        # Keys are minted deterministically by mock_site: author, then work, then edition.
        work = mock_site.get("/works/OL1W")
        assert row.ol_key == "/works/OL1W"  # the row's ol_key is the new work (the hub)
        assert work.authors[0]["author"]["key"] == "/authors/OL1A"
        assert mock_site.get("/authors/OL1A").name == "Kenneth Grahame"
        # The new edition links back to the freshly minted work.
        assert mock_site.get("/books/OL1M").dict()["works"] == [{"key": "/works/OL1W"}]

    def test_invalid_create_relational_fails(self, queue_db, mock_site):
        # A bare work (no linked author or edition) is rejected (use create-raw instead).
        item = _queue(queue_db, {"op": "create-relational", "work": {"title": "T"}})

        item.single_import()

        row = queue_db.select("import_item", where="id=1", vars={})[0]
        assert row.status == "failed"
        assert row.error == "create-relational-invalid"
        # Nothing was written: no orphan work from a rejected bundle.
        assert mock_site.get("/works/OL1W") is None
