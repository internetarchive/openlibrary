from unittest.mock import MagicMock

import pytest

from openlibrary.solr.updater import edition as edition_module
from openlibrary.solr.updater.edition import EditionSolrBuilder, EditionSolrUpdater, sort_title
from openlibrary.tests.solr.test_update import FakeDataProvider, make_edition


class TestEditionSolrUpdater:
    @pytest.mark.asyncio
    async def test_deletes_old_orphans(self):
        req, new_keys = await EditionSolrUpdater(FakeDataProvider()).update_key(
            {
                "key": "/books/OL1M",
                "type": {"key": "/type/edition"},
                "works": [{"key": "/works/OL1W"}],
            }
        )

        assert req.deletes == ["/works/OL1M"]
        assert req.adds == []
        assert new_keys == ["/works/OL1W"]

    @pytest.mark.asyncio
    async def test_enqueues_orphans_as_works(self):
        req, new_keys = await EditionSolrUpdater(FakeDataProvider()).update_key({"key": "/books/OL1M", "type": {"key": "/type/edition"}})

        assert req.deletes == []
        assert req.adds == []
        assert new_keys == ["/works/OL1M"]


class TestSolrSelectWork:
    def test_returns_work_key(self, monkeypatch):
        get = MagicMock(return_value=MagicMock(json=lambda: {"response": {"docs": [{"key": "/works/OL1W"}]}}))
        monkeypatch.setattr(edition_module.httpx2, "get", get)
        monkeypatch.setattr(edition_module, "get_solr_base_url", lambda: "http://solr:8983/solr/ol")

        assert edition_module.solr_select_work("/books/OL1M") == "/works/OL1W"
        get.assert_called_once_with(
            "http://solr:8983/solr/ol/select",
            params={"wt": "json", "q": "edition_key:OL1M", "rows": 1, "fl": "key"},
            timeout=None,
            follow_redirects=True,
        )

    def test_rejects_invalid_key_without_request(self, monkeypatch):
        get = MagicMock()
        monkeypatch.setattr(edition_module.httpx2, "get", get)

        assert edition_module.solr_select_work("/books/OL1M?evil") is None
        get.assert_not_called()


@pytest.mark.parametrize(
    ("title", "subtitle", "expected"),
    [
        ("The Great Gatsby", None, "Great Gatsby, The"),
        ("Dune", None, "Dune"),
        ("The Hobbit", "There and Back Again", "Hobbit: There and Back Again, The"),
        ("L'amour", None, "amour, L'"),
    ],
)
def test_sort_title(title, subtitle, expected):
    assert sort_title(title, subtitle) == expected


class TestEditionSolrBuilder:
    def test_identifiers(self):
        edition = make_edition(
            identifiers={
                "Some.Weird.Key##": ["  id-1  ", None, "id-1", "id-2  "],
                "foo": [None],
            }
        )

        assert EditionSolrBuilder(edition, solr_work={}, db_work=None, db_authors=[])._identifiers == {
            "id_some_weird_key": ["id-1", "id-2"],
        }
