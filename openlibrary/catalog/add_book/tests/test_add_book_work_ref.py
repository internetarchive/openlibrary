"""A record that names its Open Library work should get that work (#9471).

The id is supplied by a third party, so it is verified before use; one that does
not resolve to a work falls back to the ordinary author/title work matching.
"""

import logging

import pytest

from openlibrary.catalog import add_book
from openlibrary.catalog.add_book import find_named_work, find_ol_work_ref, load, resolve_work_ref


@pytest.fixture
def ia_writeback(monkeypatch):
    """Prevent ia writeback from making live requests."""
    monkeypatch.setattr(add_book, "update_ia_metadata_for_ol_edition", lambda olid: {})


def _save_work(mock_site, key="/works/OL100W", title="Unrelated Title"):
    mock_site.save({"key": key, "type": {"key": "/type/work"}, "title": title})
    return key


def _rec(**overrides):
    rec = {
        "title": "Finding Existing Works",
        "source_records": ["test:001"],
        "authors": [{"name": "John Smith"}],
        "publishers": ["Black Spot"],
        "publish_date": "2011",
        "isbn_10": ["1250144051"],
    }
    return rec | overrides


class TestFindOlWorkRef:
    def test_names_the_work_it_carries(self):
        assert find_ol_work_ref({"openlibrary_work": "OL45883W"}) == "/works/OL45883W"

    def test_absent_is_none(self):
        assert find_ol_work_ref({"title": "test"}) is None

    def test_empty_is_none(self):
        assert find_ol_work_ref({"openlibrary_work": ""}) is None


class TestResolveWorkRef:
    def test_existing_work_resolves_to_itself(self, mock_site):
        key = _save_work(mock_site)
        assert resolve_work_ref(key) == key

    def test_missing_key_does_not_resolve(self, mock_site):
        assert resolve_work_ref("/works/OL999999W") is None

    def test_redirect_resolves_to_its_target(self, mock_site):
        target = _save_work(mock_site)
        mock_site.save({"key": "/works/OL77W", "type": {"key": "/type/redirect"}, "location": target})
        assert resolve_work_ref("/works/OL77W") == target

    def test_a_redirect_chain_is_not_followed_past_one_hop(self, mock_site):
        target = _save_work(mock_site)
        mock_site.save({"key": "/works/OL78W", "type": {"key": "/type/redirect"}, "location": target})
        mock_site.save({"key": "/works/OL77W", "type": {"key": "/type/redirect"}, "location": "/works/OL78W"})
        assert resolve_work_ref("/works/OL77W") is None

    def test_non_work_does_not_resolve(self, mock_site):
        mock_site.save({"key": "/works/OL5W", "type": {"key": "/type/edition"}, "title": "test"})
        assert resolve_work_ref("/works/OL5W") is None


def test_a_dangling_work_id_is_logged_against_its_source(mock_site, caplog):
    with caplog.at_level(logging.WARNING):
        assert find_named_work({"source_records": ["lenny:9"], "openlibrary_work": "OL999999W"}) is None
    assert "lenny:9" in caplog.text
    assert "does not resolve to a work" in caplog.text


class TestLoadEndToEnd:
    def test_new_edition_joins_the_named_work(self, mock_site, add_languages, ia_writeback):
        work = _save_work(mock_site)
        reply = load(_rec(openlibrary_work="OL100W"))
        assert reply["success"] is True
        assert reply["edition"]["status"] == "created"
        assert reply["work"]["key"] == work
        assert reply["work"]["status"] == "matched"
        assert mock_site.get(reply["edition"]["key"]).works[0]["key"] == work

    def test_named_work_wins_over_author_title_match(self, mock_site, add_languages, ia_writeback):
        mock_site.save({"key": "/authors/OL20A", "type": {"key": "/type/author"}, "name": "John Smith"})
        mock_site.save(
            {
                "key": "/works/OL16W",
                "type": {"key": "/type/work"},
                "title": "Finding existing works",
                "authors": [{"author": "/authors/OL20A", "type": {"key": "/type/author_role"}}],
            }
        )
        named = _save_work(mock_site)
        reply = load(_rec(openlibrary_work="OL100W"))
        assert reply["work"]["key"] == named

    def test_named_work_is_followed_through_a_redirect(self, mock_site, add_languages, ia_writeback):
        target = _save_work(mock_site)
        mock_site.save({"key": "/works/OL77W", "type": {"key": "/type/redirect"}, "location": target})
        reply = load(_rec(openlibrary_work="OL77W"))
        assert reply["work"]["key"] == target

    def test_a_dangling_id_falls_back_to_author_title_matching(self, mock_site, add_languages, ia_writeback):
        mock_site.save({"key": "/authors/OL20A", "type": {"key": "/type/author"}, "name": "John Smith"})
        mock_site.save(
            {
                "key": "/works/OL16W",
                "type": {"key": "/type/work"},
                "title": "Finding existing works",
                "authors": [{"author": "/authors/OL20A", "type": {"key": "/type/author_role"}}],
            }
        )
        reply = load(_rec(openlibrary_work="OL999999W"))
        assert reply["success"] is True
        assert reply["work"]["key"] == "/works/OL16W"

    def test_a_dangling_id_with_no_match_creates_a_work(self, mock_site, add_languages, ia_writeback):
        reply = load(_rec(openlibrary_work="OL999999W"))
        assert reply["success"] is True
        assert reply["work"]["status"] == "created"

    def test_the_field_is_not_saved_on_the_edition(self, mock_site, add_languages, ia_writeback):
        _save_work(mock_site)
        reply = load(_rec(openlibrary_work="OL100W"))
        assert "openlibrary_work" not in mock_site.get(reply["edition"]["key"]).dict()

    def test_preview_resolves_the_work_without_writing(self, mock_site, add_languages, ia_writeback):
        work = _save_work(mock_site)
        before = len(list(mock_site.things({"type": "/type/edition"})))
        reply = load(_rec(openlibrary_work="OL100W"), save=False)
        assert reply["work"]["key"] == work
        assert reply.get("preview") is True
        assert len(list(mock_site.things({"type": "/type/edition"}))) == before

    def test_an_existing_edition_keeps_its_own_work(self, mock_site, add_languages, ia_writeback):
        first = load(_rec())
        other = _save_work(mock_site)
        reply = load(_rec(source_records=["test:002"], openlibrary_work="OL100W"))
        assert reply["edition"]["key"] == first["edition"]["key"]
        assert reply["work"]["key"] == first["work"]["key"] != other
