from unittest.mock import Mock

import pytest

from openlibrary.core import cache
from openlibrary.settings import get_settings

from .. import events


class TestMemcacheInvalidater:
    def test_seed_to_key(self):
        m = events.MemcacheInvalidater()
        assert m.seed_to_key({"key": "/books/OL1M"}) == "/books/OL1M"
        assert m.seed_to_key("subject:love") == "/subjects/love"
        assert m.seed_to_key("place:san_francisco") == "/subjects/place:san_francisco"
        assert m.seed_to_key("person:mark_twain") == "/subjects/person:mark_twain"
        assert m.seed_to_key("time:2000") == "/subjects/time:2000"

    def test_find_lists(self):
        changeset = {
            "changes": [{"key": "/people/anand/lists/OL1L", "revision": 1}],
            "old_docs": [None],
            "docs": [
                {
                    "key": "/people/anand/lists/OL1L",
                    "type": {"key": "/type/list"},
                    "revision": 1,
                    "seeds": [{"key": "/books/OL1M"}, "subject:love"],
                }
            ],
        }
        m = events.MemcacheInvalidater()
        assert sorted(m.find_lists(changeset)) == [
            "d/books/OL1M",
            "d/people/anand",
            "d/subjects/love",
        ]

    def test_find_lists2(self):
        changeset = {
            "changes": [{"key": "/people/anand/lists/OL1L", "revision": 2}],
            "old_docs": [
                {
                    "key": "/people/anand/lists/OL1L",
                    "type": {"key": "/type/list"},
                    "revision": 1,
                    "seeds": [{"key": "/books/OL1M"}, "subject:love"],
                }
            ],
            "docs": [
                {
                    "key": "/people/anand/lists/OL1L",
                    "type": {"key": "/type/list"},
                    "revision": 2,
                    "seeds": [
                        {"key": "/authors/OL1A"},
                        "subject:love",
                        "place:san_francisco",
                    ],
                }
            ],
        }

        m = events.MemcacheInvalidater()
        keys = sorted(set(m.find_lists(changeset)))
        assert keys == [
            "d/authors/OL1A",
            "d/books/OL1M",
            "d/people/anand",
            "d/subjects/love",
            "d/subjects/place:san_francisco",
        ]

    def test_edition_count_for_doc(self):
        m = events.MemcacheInvalidater()

        assert m.find_edition_counts_for_doc(None) == []

        doc = {
            "key": "/books/OL1M",
            "type": {"key": "/type/edition"},
            "works": [{"key": "/works/OL1W"}],
        }
        assert m.find_edition_counts_for_doc(doc) == ["d/works/OL1W"]

    def test_find_keys(self):
        m = events.MemcacheInvalidater()

        changeset = {
            "changes": [{"key": "/sandbox", "revision": 1}],
            "old_docs": [None],
            "docs": [
                {
                    "key": "/sandbox",
                    "type": {"key": "/type/page"},
                    "revision": 1,
                    "title": "Sandbox",
                }
            ],
        }
        assert m.find_keys(changeset) == ["d/sandbox"]


EDITION_SAVE = {
    "changes": [{"key": "/books/OL1M", "revision": 2}],
    "old_docs": [{"key": "/books/OL1M", "type": {"key": "/type/edition"}, "works": [{"key": "/works/OL1W"}]}],
    "docs": [{"key": "/books/OL1M", "type": {"key": "/type/edition"}, "works": [{"key": "/works/OL1W"}]}],
}


class TestInvalidateMemcache:
    @pytest.fixture
    def infobase_memcache(self, monkeypatch):
        client = Mock()
        monkeypatch.setattr(events, "get_memcache", lambda: client)
        return client

    def test_deletes_from_memcached(self, infobase_memcache):
        cache.valkey_cache.set("d/works/OL1W", {"e": 1})
        events.invalidate_memcache(EDITION_SAVE)
        assert sorted(infobase_memcache.delete_multi.call_args.args[0]) == ["d/books/OL1M", "d/works/OL1W"]
        assert cache.valkey_cache.get("d/works/OL1W") == {"e": 1}

    def test_deletes_from_valkey_when_tuple_keys_live_there(self, monkeypatch, infobase_memcache):
        monkeypatch.setattr(get_settings(), "memoize_tuple_keys_to_valkey", True)
        monkeypatch.setattr(get_settings(), "async_cache_url", "redis://ol-valkey:6379/")

        @cache.memoize(engine="memcache", key=lambda key: ("d" + key, "e"))
        def edition_count(key):
            return edition_count.value

        edition_count.value = 1
        edition_count("/works/OL1W")
        cache.valkey_cache.set("d/works/OL2W", {"e": 5})

        events.invalidate_memcache(EDITION_SAVE)
        edition_count.value = 2
        assert edition_count("/works/OL1W") == 2
        assert cache.valkey_cache.get("d/works/OL2W") == {"e": 5}
        infobase_memcache.delete_multi.assert_called_once()

    def test_nothing_to_invalidate(self, infobase_memcache):
        events.invalidate_memcache({"changes": [], "docs": [], "old_docs": []})
        infobase_memcache.delete_multi.assert_not_called()
