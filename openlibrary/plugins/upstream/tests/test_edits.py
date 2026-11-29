"""Unit tests for the Librarian Merge Queue URL/title helpers.

Covers the EDITION_MERGE request type (#14774) alongside the existing
WORK_MERGE and AUTHOR_MERGE types.
"""

import pytest
import web

from infogami.infobase import client, common
from openlibrary.core.edits import CommunityEditsQueue
from openlibrary.plugins.upstream import models
from openlibrary.plugins.upstream.edits import community_edits_queue
from openlibrary.utils import dicthash
from openlibrary.utils.request_context import site


@pytest.fixture(autouse=True, scope="module")
def setup_models():
    # Configure test database settings before calling models.setup().
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(web.config, "db_parameters", {"dbn": "sqlite", "db": ":memory:"})
        models.setup()
        yield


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

    def add(self, docs):
        self.docs.update((doc["key"], doc) for doc in docs)


class TestCreateUrl:
    def test_work_merge_url(self):
        url = community_edits_queue.create_url(CommunityEditsQueue.TYPE["WORK_MERGE"], ["OL1W", "OL2W"])
        assert url == "/works/merge?records=OL1W,OL2W"

    def test_work_merge_url_with_primary(self):
        url = community_edits_queue.create_url(CommunityEditsQueue.TYPE["WORK_MERGE"], ["OL1W", "OL2W"], primary="OL2W")
        assert url == "/works/merge?records=OL1W,OL2W&primary=OL2W"

    def test_author_merge_url(self):
        url = community_edits_queue.create_url(CommunityEditsQueue.TYPE["AUTHOR_MERGE"], ["OL1A", "OL2A"])
        assert url == "/authors/merge?records=OL1A,OL2A"

    def test_edition_merge_url(self):
        url = community_edits_queue.create_url(CommunityEditsQueue.TYPE["EDITION_MERGE"], ["OL1M", "OL2M"])
        assert url == "/books/merge?records=OL1M,OL2M"

    def test_edition_merge_url_with_primary(self):
        url = community_edits_queue.create_url(CommunityEditsQueue.TYPE["EDITION_MERGE"], ["OL1M", "OL2M"], primary="OL1M")
        assert url == "/books/merge?records=OL1M,OL2M&primary=OL1M"

    def test_unknown_type_url(self):
        assert community_edits_queue.create_url(999, ["OL1M"]) == ""


class TestCreateTitle:
    def setup_method(self, method):
        web.ctx.site = MockSite()
        site.set(web.ctx.site)

    def test_edition_merge_title(self):
        web.ctx.site.add(
            [
                {"key": "/type/edition", "type": {"key": "/type/type"}},
                {"key": "/books/OL1M", "type": {"key": "/type/edition"}, "title": "A Duplicated Edition"},
            ]
        )
        title = community_edits_queue.create_title(CommunityEditsQueue.TYPE["EDITION_MERGE"], ["OL1M", "OL2M"])
        assert title == "A Duplicated Edition"

    def test_edition_merge_title_unknown(self):
        web.ctx.site.add([{"key": "/type/edition", "type": {"key": "/type/type"}}])
        title = community_edits_queue.create_title(CommunityEditsQueue.TYPE["EDITION_MERGE"], ["OL9M"])
        assert title == "Unknown record"


def test_edition_merge_type_registered():
    assert CommunityEditsQueue.TYPE["EDITION_MERGE"] == 3
