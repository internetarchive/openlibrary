import asyncio
import threading
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import cashews
import pytest

from openlibrary.contribute import initiatives, pool
from openlibrary.core import async_cache, cache
from openlibrary.core.auth import TimedOneTimePassword as OTP
from openlibrary.core.bookshelves import Bookshelves
from openlibrary.plugins.openlibrary import home_member
from openlibrary.plugins.upstream import lenny
from openlibrary.settings import get_settings
from openlibrary.utils.async_utils import async_bridge


def switch(monkeypatch, on: bool, url: str) -> None:
    monkeypatch.setattr(get_settings(), "memoize_to_valkey", on)
    monkeypatch.setattr(get_settings(), "async_cache_url", url)


@pytest.fixture
def on_valkey(monkeypatch):
    switch(monkeypatch, True, "redis://ol-valkey:6379/")


def in_valkey(key):
    return cache.valkey_cache.get(key)


class TestSharedCache:
    @pytest.mark.parametrize(
        ("on", "url", "expected"),
        [
            (False, "mem://", "memcache"),
            (False, "redis://ol-valkey:6379/", "memcache"),
            (True, "mem://", "memcache"),
            (True, "redis://ol-valkey:6379/", "valkey"),
            (True, "rediss://ol-valkey:6379/", "valkey"),
        ],
    )
    def test_valkey_only_when_on_with_a_valkey_url(self, monkeypatch, on, url, expected):
        switch(monkeypatch, on, url)
        assert cache.shared_cache() is {"memcache": cache.memcache_cache, "valkey": cache.valkey_cache}[expected]
        assert cache.memoize_cache("memcache") is cache.shared_cache()

    def test_scripts_without_settings_use_memcache(self, monkeypatch):
        monkeypatch.setattr("openlibrary.settings._settings", None)
        assert cache.shared_cache() is cache.memcache_cache

    def test_follows_a_patched_get_memcache(self, monkeypatch):
        fake = cache.MemoryCache()
        monkeypatch.setattr(cache, "get_memcache", lambda: fake)
        assert cache.shared_cache() is fake


class TestInSharedCache:
    def test_memcache_calls_run_inline(self):
        assert async_bridge.run(cache.in_shared_cache(threading.current_thread)) is async_bridge._thread

    @pytest.mark.usefixtures("on_valkey")
    def test_a_write_on_the_bridge_loop_reaches_valkey(self):
        async def write():
            await cache.in_shared_cache(lambda: cache.shared_cache().set("k", 1))

        async_bridge.run(write())
        assert in_valkey("k") == 1


class TestSharedMulti:
    @pytest.fixture
    def async_valkey(self, monkeypatch):
        """A fresh in-process stand-in for ``async_cache.cache``'s Valkey."""
        backend = cashews.Cache()
        backend.setup("mem://", check_interval=0)
        monkeypatch.setattr(async_cache, "cache", backend)
        return backend

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("on_valkey")
    async def test_the_serving_loop_awaits_valkey_without_a_thread(self, monkeypatch, async_valkey):
        monkeypatch.setattr(async_cache, "_valkey_loop", asyncio.get_running_loop())
        monkeypatch.setattr(asyncio, "to_thread", lambda *a, **kw: pytest.fail("used a worker thread"))
        await cache.shared_set_multi({"k": {"status": "open"}}, expires=60)
        assert await cache.shared_get_multi(["k", "missing"]) == {"k": {"status": "open"}}
        # Stored as ValkeyCache stores it, so the sync callers' entries and these are the same.
        assert await async_valkey.get("k") == '{"status": "open"}'

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("on_valkey")
    async def test_a_skipped_valkey_reads_as_a_miss_and_drops_writes(self, monkeypatch, async_valkey):
        monkeypatch.setattr(async_cache, "_valkey_loop", asyncio.get_running_loop())
        await async_valkey.set("k", "1")
        monkeypatch.setattr(cache.valkey_cache, "skip_until", float("inf"))
        await cache.shared_set_multi({"j": 2}, expires=60)
        assert await cache.shared_get_multi(["k"]) == {}
        assert await async_valkey.get("j") is None

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("on_valkey")
    async def test_another_loop_reaches_valkey_through_shared_cache(self, async_valkey):
        await cache.shared_set_multi({"k": 1}, expires=60)
        assert in_valkey("k") == 1
        assert await cache.shared_get_multi(["k"]) == {"k": 1}
        assert await async_valkey.get("k") is None

    @pytest.mark.asyncio
    async def test_memcache_serves_when_valkey_is_off(self):
        await cache.shared_set_multi({"k": 1}, expires=60)
        assert cache.memcache_cache.get("k") == 1
        assert await cache.shared_get_multi(["k"]) == {"k": 1}


@pytest.mark.usefixtures("on_valkey")
class TestSitesOnValkey:
    def test_pool_serves_a_stale_entry_and_holds_one_rebuild(self):
        key = "contribute.test_shared_cache"
        cache.valkey_cache.set(key, {"at": 0.5, "value": [{"id": 1, "score": 0.25}]})
        started = threading.Event()
        release = threading.Event()

        def rebuild():
            started.set()
            release.wait(5)
            return [{"id": 2, "score": 0.75}]

        assert pool.get(key, 60, rebuild) == [{"id": 1, "score": 0.25}]
        started.wait(5)
        assert in_valkey(pool.lock_key(key)) > 0
        assert pool.get(key, 60, lambda: pytest.fail("a second rebuild started")) == [{"id": 1, "score": 0.25}]
        release.set()
        for t in threading.enumerate():
            if t.name == pool.thread_name(key):
                t.join()
        entry = in_valkey(key)
        assert entry["value"] == [{"id": 2, "score": 0.75}]
        assert isinstance(entry["at"], float)
        assert in_valkey(pool.lock_key(key)) is None

    def test_initiative_start_date_is_kept_until_frozen_again(self):
        added = initiatives.Initiative("added", 1, None, ("covers",))
        site = SimpleNamespace(store={added.store_key: {"frozen_at": "2026-11-01T00:00:00+00:00", "editions": []}})
        assert initiatives.started_at(added, site) == datetime(2026, 11, 1, tzinfo=UTC)
        assert in_valkey(initiatives.started_key("added")) == "2026-11-01T00:00:00+00:00"
        del site.store[added.store_key]
        assert initiatives.started_at(added, site) == datetime(2026, 11, 1, tzinfo=UTC)
        cache.shared_cache().delete(initiatives.started_key("added"))
        assert initiatives.started_at(added, site) is None

    def test_reading_log_version_is_added_once_and_changed(self):
        version = Bookshelves.reading_log_version("alice")
        assert isinstance(version, str)
        assert Bookshelves.reading_log_version("alice") == version
        Bookshelves.reading_log_changed("alice")
        assert Bookshelves.reading_log_version("alice") != version

    def test_shelf_order_is_cached_from_the_bridge_loop(self):
        with (
            patch("openlibrary.core.bookshelves.fetch_all", new_callable=AsyncMock, return_value=[{"work_id": 42}, {"work_id": 7}]),
            patch.object(Bookshelves, "SOLR_SORT_FIELDS", {"title": None}),
            patch("openlibrary.plugins.worksearch.code.run_solr_query_async", new_callable=AsyncMock) as solr,
        ):
            solr.return_value = SimpleNamespace(error=None, num_found=2, raw_resp={}, docs=[{"key": "/works/OL7W"}, {"key": "/works/OL42W"}])
            first = async_bridge.run(Bookshelves.get_shelf_order("alice", 1, "title", []))
            again = async_bridge.run(Bookshelves.get_shelf_order("alice", 1, "title", []))
        assert first == again == [7, 42]
        assert solr.await_count == 1

    def test_home_page_parts_round_trip(self):
        home_member.cache_html("reader", "loans", "<section>é</section>", "v1:en:")
        home_member.cache_html("reader", "loans", "<section>fr</section>", "v1:fr:")
        assert home_member.get_cached_html("reader", "loans", "v1:en:") == "<section>é</section>"
        assert home_member.get_cached_html("reader", "loans", "v1:fr:") == "<section>fr</section>"
        home_member.invalidate_cache("reader")
        assert home_member.get_cached_html("reader", "loans", "v1:en:") is None

    def test_lenny_discovery_is_cached(self, monkeypatch):
        metadata = {
            "issuer": "https://lenny.example.org",
            "authorization_endpoint": "https://lenny.example.org/authorize",
            "token_endpoint": "https://lenny.example.org/token",
            "code_challenge_methods_supported": ["S256"],
            "authorization_response_iss_parameter_supported": True,
        }
        calls = []

        def fake_get(url, timeout=None):
            calls.append(url)
            return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: metadata)

        monkeypatch.setattr(lenny.requests, "get", fake_get)
        assert lenny.discover("https://lenny.example.org") == metadata
        assert lenny.discover("https://lenny.example.org") == metadata
        assert len(calls) == 1

    def test_lenny_pending_state_is_single_use(self):
        pending = {"issuer": "https://lenny.example.org", "code_verifier": "v", "edition_key": "/books/OL1M"}
        cache.shared_cache().set(lenny._state_key("abc"), pending, expires=600)
        assert lenny.take_state("abc") == pending
        assert lenny.take_state("abc") is None

    def test_otp_rate_limits(self):
        assert OTP.is_ratelimited(service_ip="1.1.1.1", email="a@example.org") is None
        assert OTP.is_ratelimited(service_ip="1.1.1.1", email="a@example.org")["error"] == "ratelimit"
        assert in_valkey("otp-global:email:a@example.org") == 1
        for ip in ("2.2.2.2", "3.3.3.3"):
            assert OTP.is_ratelimited(service_ip=ip, email="a@example.org") is None
        assert OTP.is_ratelimited(service_ip="4.4.4.4", email="a@example.org")["ratelimit"]["key"] == "otp-global:email:a@example.org"
