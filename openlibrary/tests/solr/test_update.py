from types import MappingProxyType
from typing import TYPE_CHECKING

import httpx
import pytest
from httpx import ConnectError

from openlibrary.solr import update
from openlibrary.solr.data_provider import (
    DataProvider,
    WorkReadingLogSolrSummary,
    get_all_trending_fields,
)

if TYPE_CHECKING:
    from openlibrary.core.ratings import WorkRatingsSummary

author_counter = 0
edition_counter = 0
work_counter = 0
tag_counter = 0


def make_tag(**kw):
    """
    Create a fake tag (a genre, subgenre, or audience record)

    :param kw: tag data
    :rtype: dict
    """
    global tag_counter
    tag_counter += 1
    kw.setdefault("key", "/tags/OL%dT" % tag_counter)
    kw.setdefault("type", {"key": "/type/tag"})
    kw.setdefault("name", "Foo Tag")
    kw.setdefault("tag_type", "genre")
    return kw


def make_author(**kw):
    """
    Create a fake author

    :param kw: author data
    :rtype: dict
    """
    global author_counter
    author_counter += 1
    kw.setdefault("key", "/authors/OL%dA" % author_counter)
    kw.setdefault("type", {"key": "/type/author"})
    kw.setdefault("name", "Foo")
    return kw


def make_edition(work=None, **kw):
    """
    Create a fake edition

    :param dict work: Work dict which this is an edition of
    :param kw: edition data
    :rtype: dict
    """
    global edition_counter
    edition_counter += 1
    kw.setdefault("key", "/books/OL%dM" % edition_counter)
    kw.setdefault("type", {"key": "/type/edition"})
    kw.setdefault("title", "Foo")
    if work:
        kw.setdefault("works", [{"key": work["key"]}])
    return kw


def make_work(**kw):
    """
    Create a fake work

    :param kw:
    :rtype: dict
    """
    global work_counter
    work_counter += 1
    kw.setdefault("key", "/works/OL%dW" % work_counter)
    kw.setdefault("type", {"key": "/type/work"})
    kw.setdefault("title", "Foo")
    return kw


class FakeDataProvider(DataProvider):
    """Stub data_provider and methods which are used by build_data."""

    docs: tuple = ()
    docs_by_key: MappingProxyType = MappingProxyType({})

    def __init__(self, docs=None):
        docs = docs or []
        """
        :param list[dict] docs: Documents in the DataProvider
        """
        self.docs = docs
        self.docs_by_key = {doc["key"]: doc for doc in docs}

    def add_docs(self, docs):
        self.docs.extend(docs)
        self.docs_by_key.update({doc["key"]: doc for doc in docs})

    def find_redirects(self, key):
        return []

    async def get_document(self, key):
        return self.docs_by_key.get(key)

    def get_editions_of_work(self, work):
        return [doc for doc in self.docs if {"key": work["key"]} in doc.get("works", [])]

    def get_metadata(self, id):
        return {}

    async def get_trending_data(self, work_key: str) -> dict:
        return dict.fromkeys(get_all_trending_fields(), 0)

    def get_work_ratings(self, work_key: str) -> WorkRatingsSummary | None:
        return None

    def get_work_reading_log(self, work_key: str) -> WorkReadingLogSolrSummary | None:
        return None


class Test_update_keys:
    @classmethod
    def setup_class(cls):
        update.data_provider = FakeDataProvider()

    @pytest.mark.asyncio
    async def test_delete(self):
        update.data_provider.add_docs(
            [
                {"key": "/works/OL23W", "type": {"key": "/type/delete"}},
                make_author(key="/authors/OL23A", type={"key": "/type/delete"}),
                {"key": "/books/OL23M", "type": {"key": "/type/delete"}},
            ]
        )
        update_state = await update.update_keys(
            [
                "/works/OL23W",
                "/authors/OL23A",
                "/books/OL23M",
            ],
            update="quiet",
        )
        assert set(update_state.deletes) == {
            "/works/OL23W",
            "/authors/OL23A",
            "/books/OL23M",
        }
        assert update_state.adds == []

    @pytest.mark.asyncio
    async def test_redirects(self):
        update.data_provider.add_docs(
            [
                {
                    "key": "/books/OL23M",
                    "type": {"key": "/type/redirect"},
                    "location": "/books/OL24M",
                },
                {"key": "/books/OL24M", "type": {"key": "/type/delete"}},
            ]
        )
        update_state = await update.update_keys(["/books/OL23M"], update="quiet")
        assert update_state.deletes == ["/books/OL23M", "/books/OL24M"]
        assert update_state.adds == []

    @pytest.mark.asyncio
    async def test_raise_on_error_is_passed_to_solr_update(self, monkeypatch):
        update.data_provider.add_docs([make_work(key="/works/OL25W")])
        calls = []

        async def fake_solr_update(update_request, skip_id_check, raise_on_failure=False):
            calls.append(raise_on_failure)

        monkeypatch.setattr(update, "solr_update", fake_solr_update)

        await update.update_keys(["/works/OL25W"], raise_on_error=True)

        assert calls == [True]

    @pytest.mark.asyncio
    async def test_raise_on_error_skips_non_solr_key_errors(self, monkeypatch):
        update.data_provider.add_docs([make_work(key="/works/OL26W")])

        class FailingUpdater:
            def key_test(self, key):
                return True

            async def preload_keys(self, keys):
                pass

            async def update_key(self, thing):
                raise ValueError("Malformed work data")

        monkeypatch.setattr(update, "get_solr_updaters", lambda: [FailingUpdater()])

        await update.update_keys(["/works/OL26W"], raise_on_error=True)

    @pytest.mark.asyncio
    async def test_raise_on_error_propagates_solr_transport_errors(self, monkeypatch):
        update.data_provider.add_docs([make_work(key="/works/OL27W")])

        class FailingUpdater:
            def key_test(self, key):
                return True

            async def preload_keys(self, keys):
                pass

            async def update_key(self, thing):
                raise ConnectError("Solr unavailable")

        monkeypatch.setattr(update, "get_solr_updaters", lambda: [FailingUpdater()])

        with pytest.raises(ConnectError, match="Solr unavailable"):
            await update.update_keys(["/works/OL27W"], raise_on_error=True)

    @pytest.mark.asyncio
    async def test_raise_on_error_skips_solr_client_errors(self, monkeypatch):
        update.data_provider.add_docs([make_work(key="/works/OL28W")])
        request = httpx.Request("POST", "http://solr/query")

        class FailingUpdater:
            def key_test(self, key):
                return True

            async def preload_keys(self, keys):
                pass

            async def update_key(self, thing):
                raise httpx.HTTPStatusError("Bad query", request=request, response=httpx.Response(400, request=request))

        monkeypatch.setattr(update, "get_solr_updaters", lambda: [FailingUpdater()])

        await update.update_keys(["/works/OL28W"], raise_on_error=True)
