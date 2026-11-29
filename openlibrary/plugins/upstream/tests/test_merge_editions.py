"""Tests for the edition merge engine (#14774).

The edition merge reuses the generic BasicMergeEngine / BasicRedirectEngine
infrastructure (the same engine author merges use) to redirect duplicate
editions onto a single master edition.
"""

import web

from infogami.infobase import client, common
from openlibrary.plugins.upstream import models
from openlibrary.plugins.upstream.merge_editions import (
    EditionMergeEngine,
    EditionRedirectEngine,
)
from openlibrary.utils import dicthash
from openlibrary.utils.request_context import site


def setup_module(mod):
    web.config.db_parameters = {"dbn": "sqlite", "db": ":memory:"}
    models.setup()


class MockSite(client.Site):
    class Seq:
        def next_value(self, name):
            return 1

    def __init__(self):
        self.seq = self.Seq()
        self.store = {}
        self.docs = {}
        self.query_results = {}

    def get(self, key):
        doc = self.docs.get(key)
        if doc is None:
            return None
        data = self._process_dict(common.parse_query(doc))
        return client.create_thing(self, key, data)

    def things(self, query):
        return self.query_results.get(dicthash(query), [])

    def get_many(self, keys):
        return [self.get(k) for k in keys]

    def _get_backreferences(self, thing):
        return {}

    def save_many(self, docs, comment=None, data=None, action=None):
        self.add(docs)
        return [{"key": d["key"], "revision": 1} for d in docs]

    def add(self, docs):
        self.docs.update((doc["key"], doc) for doc in docs)


TYPE_EDITION = {"key": "/type/edition", "type": {"key": "/type/type"}}


class TestEditionMergeEngine:
    def setup_method(self, method):
        self.engine = EditionMergeEngine(EditionRedirectEngine())
        web.ctx.site = MockSite()
        site.set(web.ctx.site)

    def test_redirection(self):
        web.ctx.site.add(
            [
                TYPE_EDITION,
                {"key": "/books/OL1M", "type": {"key": "/type/edition"}, "title": "Book", "works": [{"key": "/works/OL1W"}]},
                {"key": "/books/OL2M", "type": {"key": "/type/edition"}, "title": "Book", "works": [{"key": "/works/OL1W"}]},
            ]
        )

        self.engine.merge("/books/OL1M", ["/books/OL2M"])

        # The duplicate becomes a redirect to the master.
        assert web.ctx.site.get("/books/OL2M").dict() == {
            "key": "/books/OL2M",
            "type": {"key": "/type/redirect"},
            "location": "/books/OL1M",
        }
        # The master survives as an edition.
        assert web.ctx.site.get("/books/OL1M").type.key == "/type/edition"

    def test_master_keeps_its_work(self):
        # A duplicate attached to a different work must not pollute the master's works list.
        web.ctx.site.add(
            [
                TYPE_EDITION,
                {"key": "/books/OL1M", "type": {"key": "/type/edition"}, "title": "Book", "works": [{"key": "/works/OL1W"}]},
                {"key": "/books/OL2M", "type": {"key": "/type/edition"}, "title": "Book", "works": [{"key": "/works/OL2W"}]},
            ]
        )

        self.engine.merge("/books/OL1M", ["/books/OL2M"])

        assert web.ctx.site.get("/books/OL1M").dict()["works"] == [{"key": "/works/OL1W"}]

    def test_identifiers_merged_into_master(self):
        web.ctx.site.add(
            [
                TYPE_EDITION,
                {"key": "/books/OL1M", "type": {"key": "/type/edition"}, "title": "Book", "isbn_10": ["1111111111"]},
                {"key": "/books/OL2M", "type": {"key": "/type/edition"}, "title": "Book", "isbn_10": ["2222222222"]},
            ]
        )

        self.engine.merge("/books/OL1M", ["/books/OL2M"])

        assert set(web.ctx.site.get("/books/OL1M").dict()["isbn_10"]) == {"1111111111", "2222222222"}
