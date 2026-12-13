import json

import cashews
import pytest
from pymemcache.test.utils import MockMemcacheClient

from openlibrary.core import async_cache, cache, infobase_cache
from openlibrary.plugins.openlibrary import connection
from openlibrary.plugins.openlibrary.connection import MemcacheMiddleware
from openlibrary.settings import get_settings
from openlibrary.utils.async_utils import async_bridge

WORK = json.dumps({"key": "/works/OL1W", "title": "A"})
NEW_WORK = json.dumps({"key": "/works/OL1W", "title": "B"})


class Memcached(MockMemcacheClient):
    """Like olmemcache.Client: keys may be bytes, and values come back as str."""

    def get(self, key, *args, **kwargs):
        value = super().get(key, *args, **kwargs)
        return value.decode() if isinstance(value, bytes) else value


@pytest.fixture
def to_valkey(monkeypatch):
    monkeypatch.setattr(get_settings(), "infobase_cache_to_valkey", True)
    # fresh_valkey_cache keeps the test's entries in process anyway.
    monkeypatch.setattr(get_settings(), "async_cache_url", "redis://ol-valkey:6379/")


def in_valkey(key):
    return async_bridge.run(cache.valkey_cache.backend.get("ib:" + key)) is not None


@pytest.fixture
def client():
    return infobase_cache.Client(Memcached())


def test_off_by_default_and_without_a_valkey_url(monkeypatch, client):
    client.set("/works/OL1W", WORK)
    assert client.get("/works/OL1W") == WORK
    monkeypatch.setattr(get_settings(), "infobase_cache_to_valkey", True)
    monkeypatch.setattr(get_settings(), "async_cache_url", "mem://")
    assert infobase_cache.to_valkey() is False


@pytest.mark.usefixtures("to_valkey")
class TestOn:
    def test_reads_valkey_and_writes_both(self, client):
        client.memcache.set("/works/OL1W", WORK)
        assert client.get("/works/OL1W") is None

        client.set_multi({b"/works/OL1W": NEW_WORK})
        assert client.get(b"/works/OL1W") == client.get_multi(["/works/OL1W"])["/works/OL1W"] == NEW_WORK
        assert client.memcache.get("/works/OL1W") == NEW_WORK

    def test_kept_compressed_with_an_expiry(self, client):
        client.set("/works/OL1W", WORK)
        client.add("/works/OL1W@3", WORK, time=60)
        backend = cache.valkey_cache.backend
        stored = async_bridge.run(backend.get("ib:/works/OL1W"))
        assert isinstance(stored, bytes)
        assert stored != WORK.encode()
        assert 60 < async_bridge.run(backend.get_expire("ib:/works/OL1W")) <= infobase_cache.EXPIRES
        assert 0 < async_bridge.run(backend.get_expire("ib:/works/OL1W@3")) <= 60

    def test_add_leaves_an_existing_memcached_entry(self, client):
        client.add("/works/OL1W@3", WORK, time=60)
        client.add("/works/OL1W@3", NEW_WORK, time=60)
        assert client.memcache.get("/works/OL1W@3") == WORK

    def test_store_entries_round_trip_through_valkey(self, client):
        client.set("/_store/account/x", "{}")
        assert in_valkey("/_store/account/x")
        client.memcache.delete("/_store/account/x")
        assert client.get("/_store/account/x") == "{}"

    def test_delete_removes_the_valkey_copy(self, client):
        client.set("/_store/account/x", "{}")
        client.set_multi({"/_store/account/y": "{}", "/_store/account/z": "{}"})
        client.set("/works/OL1W", WORK)
        assert all(in_valkey(k) for k in ["/_store/account/x", "/_store/account/y", "/_store/account/z", "/works/OL1W"])
        client.delete("/_store/account/x")
        client.delete_multi([b"/_store/account/y", "/works/OL1W"])
        assert [in_valkey(k) for k in ["/_store/account/x", "/_store/account/y", "/works/OL1W", "/_store/account/z"]] == [False, False, False, True]
        assert client.memcache.get("/works/OL1W") is None

    def test_delete_drops_the_in_process_type_document(self, client):
        client.set("/type/work", "{}")
        assert client.get("/type/work") == "{}"
        client.delete("/type/work")
        assert client.get("/type/work") is None

    def test_deleting_nothing_is_fine(self, client):
        assert client.delete_multi([]) is not False

    def test_store_put_leaves_no_stale_copy(self, client):
        class Conn:
            def request(self, sitename, path, method="GET", data=None):
                if method == "PUT":
                    # A reader caches the old entry while the write is in flight.
                    middleware.store_get("openlibrary.org", path)
                    self.stored = data
                return self.stored

            stored = '{"v": 1}'

        class Middleware(MemcacheMiddleware):
            def get_memcache(self, servers):
                return client

        middleware = Middleware(Conn(), [])
        path = "/_store/account/x"
        assert middleware.store_get("openlibrary.org", path) == '{"v": 1}'
        assert in_valkey(path)

        middleware.store_put("openlibrary.org", path, '{"v": 2}')
        assert not in_valkey(path)
        assert middleware.store_get("openlibrary.org", path) == '{"v": 2}'

        assert in_valkey(path)
        middleware.store_delete("openlibrary.org", path, None)
        assert not in_valkey(path)

    def test_middleware_without_memcached_servers_serves_from_valkey(self, monkeypatch):
        monkeypatch.setattr(connection, "_memcache", None)
        monkeypatch.setattr(connection.config, "memcache_servers", [], raising=False)
        monkeypatch.setattr(connection, "_update_infobase_config", lambda: None)
        monkeypatch.setattr(connection.client, "connect", lambda **kwargs: object())
        monkeypatch.setattr(get_settings(), "in_process_writes", True)

        conn = connection.OLConnection()
        middleware = conn.conn.conn
        assert isinstance(middleware, MemcacheMiddleware)
        middleware.memcache.set("/works/OL1W", WORK)
        assert middleware.memcache.get("/works/OL1W") == WORK
        assert in_valkey("/works/OL1W")

    def test_type_documents_are_kept_in_the_process(self, client):
        client.set("/type/work", "{}")
        assert client.get("/type/work") == "{}"
        async_bridge.run(cache.valkey_cache.backend.delete("ib:/type/work"))
        assert client.get("/type/work") == "{}"
        client.set("/type/work", '{"a": 1}')
        assert client.get("/type/work") == '{"a": 1}'

    def test_while_valkey_is_unreachable_memcached_serves(self, client, monkeypatch):
        backend = cashews.Cache()
        # Nothing listens on port 1: each command fails at once.
        async_cache.setup(backend, "redis://127.0.0.1:1/", suppress=False)
        monkeypatch.setitem(vars(cache.valkey_cache), "backend", backend)

        client.set("/works/OL1W", WORK)
        assert cache.valkey_cache.skip_until > 0
        assert infobase_cache.to_valkey() is False
        assert client.get("/works/OL1W") == WORK


@pytest.mark.usefixtures("to_valkey")
def test_the_async_bridge_thread_uses_memcached_without_warning(client, caplog):
    client.memcache.set("/works/OL1W", WORK)

    async def read():
        return client.get("/works/OL1W")

    assert async_bridge.run(read()) == WORK
    assert "async_bridge thread" not in caplog.text
