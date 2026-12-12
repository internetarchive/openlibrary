# This will be moved to core soon.
import json

import pytest

from infogami import config
from openlibrary.plugins.openlibrary import connection as connections
from openlibrary.settings import get_settings


class MockConnection:
    def __init__(self):
        self.docs = {}

    def request(self, sitename, path, method="GET", data=None):
        data = data or {}
        if path == "/get":
            key = data["key"]
            if key in self.docs:
                return json.dumps(self.docs[key])
        if path == "/get_many":
            keys = json.loads(data["keys"])
            return json.dumps({k: self.docs[k] for k in keys})
        else:
            return None


class TestMigrationMiddleware:
    def test_title_prefix(self):
        conn = connections.MigrationMiddleware(MockConnection())

        def add(doc):
            conn.conn.docs[doc["key"]] = doc

        def get(key):
            json_data = conn.request("openlibrary.org", "/get", data={"key": key})
            return json.loads(json_data)

        add(
            {
                "key": "/books/OL1M",
                "type": {"key": "/type/edition"},
                "title_prefix": "The",
                "title": "Book",
            }
        )

        assert get("/books/OL1M") == {
            "key": "/books/OL1M",
            "type": {"key": "/type/edition"},
            "title": "The Book",
        }

        add(
            {
                "key": "/books/OL2M",
                "type": {"key": "/type/edition"},
                "title_prefix": "The ",
                "title": "Book",
            }
        )

        assert get("/books/OL2M") == {
            "key": "/books/OL2M",
            "type": {"key": "/type/edition"},
            "title": "The Book",
        }

        add(
            {
                "key": "/books/OL3M",
                "type": {"key": "/type/edition"},
                "title_prefix": "The Book",
            }
        )

        assert get("/books/OL3M") == {
            "key": "/books/OL3M",
            "type": {"key": "/type/edition"},
            "title": "The Book",
        }

    def test_authors(self):
        conn = connections.MigrationMiddleware(MockConnection())

        def add(doc):
            conn.conn.docs[doc["key"]] = doc

        def get(key):
            json_data = conn.request("openlibrary.org", "/get", data={"key": key})
            return json.loads(json_data)

        def get_many(keys):
            data = {"keys": json.dumps(keys)}
            json_data = conn.request("openlibrary.org", "/get_many", data=data)
            return json.loads(json_data)

        add(
            {
                "key": "/works/OL1W",
                "type": {"key": "/type/work"},
                "authors": [{"type": {"key": "/type/author_role"}}],
            }
        )

        assert get("/works/OL1W") == {
            "key": "/works/OL1W",
            "type": {"key": "/type/work"},
            "authors": [],
        }
        assert get_many(["/works/OL1W"]) == {
            "/works/OL1W": {
                "key": "/works/OL1W",
                "type": {"key": "/type/work"},
                "authors": [],
            }
        }

        OL2W = {
            "key": "/works/OL2W",
            "type": {"key": "/type/work"},
            "authors": [
                {
                    "type": {"key": "/type/author_role"},
                    "author": {"key": "/authors/OL2A"},
                }
            ],
        }
        add(OL2W)

        assert get("/works/OL2W") == OL2W


class TestOLConnection:
    @pytest.mark.parametrize(("in_process_writes", "connection_types"), [(True, ["local"]), (False, ["local", "remote"])])
    def test_in_process_writes_flag(self, monkeypatch, in_process_writes, connection_types):
        monkeypatch.setattr(get_settings(), "in_process_writes", in_process_writes)
        monkeypatch.setattr(config, "memcache_servers", None, raising=False)
        monkeypatch.setattr(config, "infobase_server", "infobase:7000", raising=False)
        monkeypatch.setattr(connections.web.config, "db_parameters", {}, raising=False)
        monkeypatch.setattr(connections, "_update_infobase_config", lambda: None)
        calls = []
        monkeypatch.setattr(connections.client, "connect", lambda **kwargs: calls.append(kwargs) or object())

        conn = connections.OLConnection()

        assert [call["type"] for call in calls] == connection_types
        assert isinstance(conn.conn.conn, connections.HybridConnection) is not in_process_writes

    @pytest.mark.parametrize(("memcache_servers", "infobase_cache_to_valkey"), [(["memcached:11211"], False), ([], True)])
    def test_use_memcache_false_skips_the_document_cache(self, monkeypatch, memcache_servers, infobase_cache_to_valkey):
        monkeypatch.setattr(get_settings(), "infobase_cache_to_valkey", infobase_cache_to_valkey)
        monkeypatch.setattr(config, "memcache_servers", memcache_servers, raising=False)
        monkeypatch.setattr(config, "infobase_server", "infobase:7000", raising=False)
        monkeypatch.setattr(connections.web.config, "db_parameters", {}, raising=False)
        monkeypatch.setattr(connections, "_update_infobase_config", lambda: None)
        monkeypatch.setattr(connections.client, "connect", lambda **kwargs: object())
        monkeypatch.setattr(connections, "_memcache", object())

        assert isinstance(connections.OLConnection().conn.conn, connections.MemcacheMiddleware)
        assert not isinstance(connections.OLConnection(use_memcache=False).conn.conn, connections.MemcacheMiddleware)
