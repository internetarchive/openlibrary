"""DOAB import records (openlibrary/bookworm/adapters/doab.py) load through add_book (#14819).

The records are mapped from the real OAI-PMH responses in bookworm/tests/samples/doab/,
so these tests break if the adapter starts emitting something the catalog can't save.
"""

import dataclasses
import datetime as dt
from pathlib import Path
from typing import Final

import pytest
import web

from openlibrary.bookworm.adapters import doab
from openlibrary.bookworm.opds import OPEN_ACCESS_REL
from openlibrary.catalog import add_book
from openlibrary.catalog.add_book import load
from openlibrary.catalog.add_book.tests.test_add_book_acquisitions import ACQUISITIONS_DDL, FEED_REGISTRY_DDL
from openlibrary.core.acquisitions import Acquisition
from openlibrary.core.db import get_db
from openlibrary.utils import extract_numeric_id_from_olid

SAMPLES: Final = Path(__file__).parents[3] / "bookworm" / "tests" / "samples" / "doab"

# Languages the fixtures use beyond the shared add_languages fixture.
EXTRA_LANGUAGES: Final = [("ita", "Italian"), ("por", "Portuguese"), ("slv", "Slovenian"), ("slo", "Slovak")]


def _records() -> dict[str, doab.DoabRecord]:
    return {r.handle: r for path in sorted(SAMPLES.glob("*.xml")) for r in doab.parse_oai_page(path.read_bytes()).records}


def _import_record(number: str) -> dict:
    rec = doab.to_import_record(_records()[f"20.500.12854/{number}"])
    assert rec is not None
    return rec


@pytest.fixture
def ia_writeback(monkeypatch):
    monkeypatch.setattr(add_book, "update_ia_metadata_for_ol_edition", lambda olid: {})


@pytest.fixture
def doab_languages(mock_site, add_languages):
    for code, name in EXTRA_LANGUAGES:
        mock_site.save({"code": code, "key": f"/languages/{code}", "name": name, "type": {"key": "/type/language"}})


@pytest.fixture
def doab_registered():
    web.config.db_parameters = {"dbn": "sqlite", "db": ":memory:"}
    db = get_db()
    db.query("DROP TABLE IF EXISTS acquisitions;")
    db.query("DROP TABLE IF EXISTS feed_registry;")
    db.query(ACQUISITIONS_DDL)
    db.query(FEED_REGISTRY_DDL)
    db.insert("feed_registry", provider_name="doab", url="https://directory.doabooks.org/oai/request", feed_type="oai-pmh", data="{}")
    yield db
    db.query("DROP TABLE IF EXISTS acquisitions;")
    db.query("DROP TABLE IF EXISTS feed_registry;")


def test_doab_record_imports_edition_work_and_acquisition(mock_site, doab_languages, ia_writeback, doab_registered):
    reply = load(_import_record("62823"))
    assert reply["success"] is True
    assert reply["edition"]["status"] == "created"

    edition = mock_site.get(reply["edition"]["key"]).dict()
    assert edition["title"] == "A World of Nourishment"
    assert edition["source_records"] == ["doab:20.500.12854/62823"]
    assert edition["identifiers"]["doab"] == ["20.500.12854/62823"]
    assert edition["languages"] == [{"key": "/languages/eng"}]
    assert edition["publishers"] == ["Ledizioni"]
    assert edition["number_of_pages"] == 352
    assert "acquisitions" not in edition
    # add_book keeps only covers from ALLOWED_COVER_HOSTS, which doesn't list DOAB yet (#13682).
    assert "covers" not in edition

    work = mock_site.get(reply["work"]["key"])
    assert [mock_site.get(a.author.key).name for a in work.authors] == ["Cinzia Pieruccini", "Paola M. Rossi"]

    (row,) = Acquisition.get_by_edition(int(extract_numeric_id_from_olid(reply["edition"]["key"])))
    assert (row.provider_name, row.local_id) == ("doab", "20.500.12854/62823")
    assert row.data["acquisitions"][0]["link"]["rel"] == OPEN_ACCESS_REL


def test_editor_only_record_saves_editor_roles(mock_site, doab_languages, ia_writeback, doab_registered):
    reply = load(_import_record("101067"))
    assert reply["success"] is True
    work = mock_site.get(reply["work"]["key"])
    assert [a.role for a in work.authors] == ["Editor", "Editor", "Editor"]


def test_every_fixture_record_imports(mock_site, doab_languages, ia_writeback, doab_registered):
    mock_site.save({"code": "cat", "key": "/languages/cat", "name": "Catalan", "type": {"key": "/type/language"}})
    records = [rec for r in _records().values() if (rec := doab.to_import_record(r))]
    assert len(records) == 21
    for rec in records:
        reply = load(rec)
        assert reply["success"] is True, (rec["source_records"], reply)


def test_language_missing_from_the_catalog_fails_the_whole_record(mock_site, doab_languages, ia_writeback, doab_registered):
    # 56611 is Catalan and Spanish; without "cat" in the language table add_book rejects the record outright.
    rec = _import_record("56611")
    assert rec["languages"] == ["cat", "spa"]
    reply = load(rec)
    assert reply["success"] is False
    assert "cat" in reply["error"]


def test_doab_import_is_not_merged_into_an_edition_with_the_same_isbn_and_title(mock_site, doab_languages, ia_writeback, doab_registered, monkeypatch):
    # DOAB imports match on their handle only, like other ID_MATCHED_SOURCES, so a print
    # edition that shares the title, authors and ISBN stays a separate edition.
    monkeypatch.setattr(add_book, "add_cover", lambda url, ekey, account_key=None: None)
    rec = _import_record("129910")
    other = {k: v for k, v in rec.items() if k != "acquisitions"} | {"source_records": ["test:print"], "identifiers": {}}
    print_edition = load(other)
    reply = load(rec)
    assert reply["edition"]["status"] == "created"
    assert reply["edition"]["key"] != print_edition["edition"]["key"]


def test_reimport_matches_by_handle_even_with_changed_metadata(mock_site, doab_languages, ia_writeback, doab_registered, monkeypatch):
    # A matched re-import attaches a missing cover via update_edition_with_rec_data, which
    # skips the ALLOWED_COVER_HOSTS check that a first import gets; stub the upload.
    monkeypatch.setattr(add_book, "add_cover", lambda url, ekey, account_key=None: None)
    first = load(_import_record("62823"))
    assert first["edition"]["status"] == "created"
    retitled = _import_record("62823") | {"title": "A World of Nourishment, Revised"}
    assert add_book.build_pool(retitled) == {"doab": [first["edition"]["key"]]}
    second = load(retitled)
    assert (second["edition"]["key"], second["work"]["key"]) == (first["edition"]["key"], first["work"]["key"])


def test_forthcoming_record_imports_without_its_date(mock_site, doab_languages, ia_writeback, doab_registered):
    record = dataclasses.replace(_records()["20.500.12854/62823"], issued=(f"{dt.date.today().year + 1}-03-01",))
    rec = doab.to_import_record(record)
    assert "publish_date" not in rec
    reply = load(rec)
    assert reply["success"] is True
    assert "publish_date" not in mock_site.get(reply["edition"]["key"]).dict()
