import asyncio
import threading
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from openlibrary.contribute import initiatives, pool
from openlibrary.core import async_cache, cache
from openlibrary.core.auth import TimedOneTimePassword as OTP
from openlibrary.core.bookshelves import Bookshelves
from openlibrary.plugins.openlibrary import home_member
from openlibrary.plugins.upstream import lenny
from openlibrary.settings import get_settings
from openlibrary.utils.async_utils import async_bridge


def in_valkey(key):
    return cache.valkey_cache.get(key)


class TestSharedCache:
    @pytest.mark.parametrize("url", ["redis://ol-valkey:6379/", "rediss://ol-valkey:6379/"])
    def test_shared_urls_use_valkey(self, monkeypatch, url):
        monkeypatch.setattr(get_settings(), "async_cache_url", url)
        assert cache.shared_cache() is cache.valkey_cache

    def test_memory_url_disables_shared_cache(self, monkeypatch):
        monkeypatch.setattr(get_settings(), "async_cache_url", "mem://")
        shared = cache.shared_cache()
        assert shared.get("k") is None
        assert shared.add("k", 1) is False
        assert shared.get("k") is None
        assert OTP.is_ratelimited(service_ip="127.0.0.1", email="audit@example.org")["error"] == "ratelimit"

    def test_scripts_without_settings_disable_shared_cache(self, monkeypatch):
        monkeypatch.setattr("openlibrary.settings._settings", None)
        assert cache.shared_cache() is cache.disabled_cache


class TestInSharedCache:
    def test_disabled_calls_run_inline(self, monkeypatch):
        monkeypatch.setattr(get_settings(), "async_cache_url", "mem://")
        assert async_bridge.run(cache.in_shared_cache(threading.current_thread)) is async_bridge._thread

    def test_a_write_on_the_bridge_loop_reaches_valkey(self):
        async def write():
            await cache.in_shared_cache(lambda: cache.shared_cache().set("k", 1))

        async_bridge.run(write())
        assert in_valkey("k") == 1


class TestSharedMulti:
    @pytest.mark.asyncio
    async def test_the_serving_loop_awaits_valkey_without_a_thread(self, monkeypatch):
        monkeypatch.setattr(async_cache, "_valkey_loop", asyncio.get_running_loop())
        monkeypatch.setattr(asyncio, "to_thread", lambda *a, **kw: pytest.fail("used a worker thread"))
        await cache.shared_set_multi({"k": {"status": "open"}}, expires=60)
        assert in_valkey("k") == {"status": "open"}
        cache.valkey_cache.set("j", [1])
        assert await cache.shared_get_multi(["k", "j", "missing"]) == {"k": {"status": "open"}, "j": [1]}

    @pytest.mark.asyncio
    async def test_another_loop_reaches_valkey_through_a_thread(self):
        await cache.shared_set_multi({"k": 1}, expires=60)
        assert in_valkey("k") == 1
        assert await cache.shared_get_multi(["k"]) == {"k": 1}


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
