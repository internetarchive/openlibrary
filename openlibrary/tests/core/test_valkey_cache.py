import functools
import json
import threading
from unittest.mock import Mock

import cashews
import pytest
import redis.exceptions
from cashews.exceptions import CacheBackendInteractionError
from prometheus_client import REGISTRY

from openlibrary.core import async_cache, cache
from openlibrary.settings import get_settings
from openlibrary.utils import server_timing
from openlibrary.utils.async_utils import async_bridge


def in_valkey(key):
    return cache.valkey_cache.get(key)


def in_memcache(key):
    return cache.memcache_cache.get(key)


def use_valkey_url(monkeypatch):
    # The settings do nothing under "mem://"; fresh_valkey_cache keeps the test's entries in process anyway.
    monkeypatch.setattr(get_settings(), "async_cache_url", "redis://ol-valkey:6379/")


def turn_on_memoize_to_valkey(monkeypatch, on=True):
    monkeypatch.setattr(get_settings(), "memoize_to_valkey", on)
    use_valkey_url(monkeypatch)


@pytest.fixture
def memoize_to_valkey(monkeypatch):
    turn_on_memoize_to_valkey(monkeypatch)


@pytest.fixture
def tuple_keys_to_valkey(monkeypatch):
    monkeypatch.setattr(get_settings(), "memoize_tuple_keys_to_valkey", True)
    use_valkey_url(monkeypatch)


def counted(f):
    def wrapper(*args, **kwargs):
        wrapper.calls += 1
        return f(*args, **kwargs)

    wrapper.calls = 0
    return wrapper


class TestValkeyCache:
    def test_get_set_delete(self):
        vc = cache.valkey_cache
        assert vc.get("k") is None
        assert vc.set("k", {"a": [1, 2]}) is True
        assert vc.get("k") == {"a": [1, 2]}
        assert vc.delete("k") is True
        assert vc.get("k") is None

    def test_delete_multi(self):
        for key in ("a", "b", "c"):
            cache.valkey_cache.set(key, 1)
        cache.valkey_cache.delete_multi(["a", "b", "missing"])
        assert (in_valkey("a"), in_valkey("b"), in_valkey("c")) == (None, None, 1)

    def test_delete_multi_with_no_keys_sends_nothing(self, monkeypatch):
        backend = Mock()
        monkeypatch.setitem(vars(cache.valkey_cache), "backend", backend)
        cache.valkey_cache.delete_multi([])
        backend.delete_many.assert_not_called()

    def test_get_multi_returns_the_keys_present(self):
        cache.valkey_cache.set_multi({"a": {"x": 1}, "b": [2]}, expires=300)
        assert cache.valkey_cache.get_multi(["a", "missing", "b"]) == {"a": {"x": 1}, "b": [2]}
        assert cache.valkey_cache.get_multi([]) == {}

    def test_set_multi_with_no_keys_sends_nothing(self, monkeypatch):
        backend = Mock()
        monkeypatch.setitem(vars(cache.valkey_cache), "backend", backend)
        cache.valkey_cache.set_multi({})
        backend.set_many.assert_not_called()

    def test_values_round_trip_through_json_like_memcache(self):
        value = {"t": (1, 2), "n": None}
        cache.valkey_cache.set("k", value)
        cache.memcache_cache.set("k", value)
        assert in_valkey("k") == in_memcache("k") == {"t": [1, 2], "n": None}

    def test_set_expires(self):
        cache.valkey_cache.set("k", 1, expires=300)
        assert 0 < async_bridge.run(cache.valkey_cache.backend.get_expire("k")) <= 300

    def test_on_the_bridge_thread_it_is_a_miss(self):
        cache.valkey_cache.set("k", 1)

        async def on_bridge():
            return cache.valkey_cache.get("k"), cache.valkey_cache.set("k", 2), cache.valkey_cache.delete("k")

        assert async_bridge.run(on_bridge()) == (None, False, False)
        assert in_valkey("k") == 1

    def test_valkey_down_reads_as_a_miss(self, monkeypatch):
        backend = cashews.Cache()
        # Nothing listens on port 1: each command fails at once.
        async_cache.setup(backend, "redis://127.0.0.1:1/")
        monkeypatch.setitem(vars(cache.valkey_cache), "backend", backend)

        assert cache.valkey_cache.set("k", 1) is False
        assert cache.valkey_cache.get("k") is None
        assert cache.valkey_cache.delete("k") is False

        @cache.memoize(engine="valkey", key="square")
        @counted
        def square(x):
            return x * x

        assert square(3) == 9
        assert square(3) == 9
        assert square.__wrapped__.calls == 2

    def test_built_from_the_async_cache_url_setting(self, monkeypatch):
        monkeypatch.delitem(vars(cache.valkey_cache), "backend")
        monkeypatch.setattr(get_settings(), "async_cache_url", "redis://ol-valkey:6379/")
        setup = Mock()
        monkeypatch.setattr(async_cache, "setup", setup)
        assert cache.valkey_cache.backend is setup.call_args.args[0]
        assert setup.call_args.args[1] == "redis://ol-valkey:6379/"


class TestMemoizeValkeyEngine:
    def test_caches_in_valkey(self):
        @cache.memoize(engine="valkey", key="square", expires=60)
        @counted
        def square(x):
            return x * x

        assert square(4) == 16
        assert square(4) == 16
        assert square.__wrapped__.calls == 1
        assert in_valkey("square-4") == 16
        assert in_memcache("square-4") is None

    def test_a_hit_is_a_fresh_copy(self):
        @cache.memoize(engine="valkey", key="rows")
        def rows():
            return [{"key": "/works/OL1W"}]

        rows()[0]["work"] = "added by a caller"
        assert rows() == [{"key": "/works/OL1W"}]

    def test_none_is_not_cached(self):
        @cache.memoize(engine="valkey", key="nothing")
        @counted
        def nothing():
            return None

        nothing()
        nothing()
        assert nothing.__wrapped__.calls == 2

    def test_cacheable(self):
        @cache.memoize(engine="valkey", key="f", cacheable=lambda key, value: value > 0)
        def f(x):
            return x

        f(-1)
        f(1)
        assert in_valkey("f--1") is None
        assert in_valkey("f-1") == 1

    @pytest.mark.usefixtures("tuple_keys_to_valkey")
    def test_tuple_keys_are_refused(self):
        @cache.memoize(engine="valkey", key=lambda x: ("d" + x, "h"))
        def f(x):
            return x

        with pytest.raises(TypeError, match="string keys"):
            f("/people/x")

    def test_async_functions_are_refused(self):
        with pytest.raises(TypeError, match="only sync functions"):

            @cache.memoize(engine="valkey", key="f")
            async def f():
                return 1

    def test_called_on_the_bridge_thread_computes_each_time(self):
        @cache.memoize(engine="valkey", key="square")
        @counted
        def square(x):
            return x * x

        async def on_bridge():
            return square(5), square(5)

        assert async_bridge.run(on_bridge()) == (25, 25)
        assert square.__wrapped__.calls == 2


class TestMemoizeToValkeySetting:
    def test_off_by_default(self):
        @cache.memoize(engine="memcache", key="square")
        def square(x):
            return x * x

        square(2)
        assert in_memcache("square-2") == 4
        assert in_valkey("square-2") is None

    @pytest.mark.usefixtures("memoize_to_valkey")
    def test_string_keys_go_to_valkey(self):
        @cache.memoize(engine="memcache", key="square")
        def square(x):
            return x * x

        square(2)
        assert in_valkey("square-2") == 4
        assert in_memcache("square-2") is None

    @pytest.mark.usefixtures("memoize_to_valkey")
    def test_tuple_keys_stay_on_memcache(self):
        @cache.memoize(engine="memcache", key=lambda x: ("d" + x, "h"))
        def history(x):
            return [x]

        history("/books/OL1M")
        assert in_memcache("d/books/OL1M") == {"h": ["/books/OL1M"]}
        assert in_valkey("d/books/OL1M") is None

    def test_decided_at_call_time(self, monkeypatch):
        @cache.memoize(engine="memcache", key="square")
        def square(x):
            return x * x

        square(2)
        turn_on_memoize_to_valkey(monkeypatch)
        square(3)
        assert in_memcache("square-2") == 4
        assert in_valkey("square-3") == 9

    def test_a_mem_url_stays_on_memcache(self, monkeypatch):
        monkeypatch.setattr(get_settings(), "memoize_to_valkey", True)
        assert cache.memoize_cache("memcache") is cache.memcache_cache

    def test_scripts_without_settings_stay_on_memcache(self, monkeypatch):
        monkeypatch.setattr("openlibrary.settings._settings", None)
        assert cache.memoize_cache("memcache") is cache.memcache_cache


class TestAsyncMemoize:
    @staticmethod
    def make(**kwargs):
        async def square(x):
            return x * x if x is not None else None

        @functools.wraps(square)
        async def counting(x):
            counting.calls += 1
            return await square(x)

        counting.calls = 0
        return cache.memoize(engine="memcache", key="asquare", expires=60, **kwargs)(counting)

    @pytest.mark.asyncio
    async def test_off_by_default_uses_memcache_inline(self, monkeypatch):
        to_thread = Mock(side_effect=AssertionError("to_thread"))
        monkeypatch.setattr(cache.asyncio, "to_thread", to_thread)
        asquare = self.make()
        assert await asquare(3) == 9
        assert await asquare(3) == 9
        assert asquare.__wrapped__.calls == 1
        assert in_memcache("asquare-3") == 9
        assert in_valkey("asquare-3") is None
        to_thread.assert_not_called()

    @pytest.mark.usefixtures("memoize_to_valkey")
    @pytest.mark.asyncio
    async def test_caches_in_valkey_on_a_running_loop(self, monkeypatch):
        threads = []
        original = cache.valkey_cache._run

        def spy(*args, **kwargs):
            threads.append(threading.current_thread())
            return original(*args, **kwargs)

        monkeypatch.setattr(cache.valkey_cache, "_run", spy)
        asquare = self.make()
        assert await asquare(3) == 9
        assert await asquare(3) == 9
        assert len(threads) == 3  # get, set, get
        assert threading.main_thread() not in threads
        assert async_bridge._thread not in threads
        assert asquare.__wrapped__.calls == 1
        assert in_valkey("asquare-3") == 9
        assert in_memcache("asquare-3") is None
        assert 0 < async_bridge.run(cache.valkey_cache.backend.get_expire("asquare-3")) <= 60

    @pytest.mark.usefixtures("memoize_to_valkey")
    def test_caches_in_valkey_when_run_on_the_bridge_loop(self, caplog):
        asquare = self.make()
        running_on = []

        async def on_bridge(x):
            running_on.append(threading.current_thread())
            return await asquare(x)

        assert async_bridge.run(on_bridge(4)) == 16
        assert async_bridge.run(on_bridge(4)) == 16
        assert running_on == [async_bridge._thread] * 2
        assert asquare.__wrapped__.calls == 1
        assert in_valkey("asquare-4") == 16
        assert in_memcache("asquare-4") is None
        assert "async_bridge thread" not in caplog.text

    @pytest.mark.usefixtures("memoize_to_valkey")
    def test_wrap_from_sync_code_caches_in_valkey(self, caplog):
        asquare = self.make()
        wrapped = async_bridge.wrap(asquare)
        assert (wrapped(5), wrapped(5)) == (25, 25)
        assert asquare.__wrapped__.calls == 1
        assert in_valkey("asquare-5") == 25
        assert "async_bridge thread" not in caplog.text

    @pytest.mark.usefixtures("memoize_to_valkey")
    @pytest.mark.asyncio
    async def test_cacheable_is_respected(self):
        asquare = self.make(cacheable=lambda key, value: value != 9)
        await asquare(3)
        await asquare(3)
        await asquare(2)
        assert asquare.__wrapped__.calls == 3
        assert in_valkey("asquare-3") is None
        assert in_valkey("asquare-2") == 4

    @pytest.mark.usefixtures("memoize_to_valkey")
    @pytest.mark.asyncio
    async def test_none_is_not_cached(self):
        asquare = self.make()
        assert await asquare(None) is None
        assert await asquare(None) is None
        assert asquare.__wrapped__.calls == 2
        assert in_valkey("asquare-null") is None

    @pytest.mark.asyncio
    async def test_decided_at_call_time(self, monkeypatch):
        asquare = self.make()
        await asquare(2)
        turn_on_memoize_to_valkey(monkeypatch)
        await asquare(3)
        assert in_memcache("asquare-2") == 4
        assert in_valkey("asquare-3") == 9


class TestMemoizeCache:
    @pytest.mark.parametrize("to_valkey", [False, True])
    def test_a_delete_through_it_invalidates_the_entry(self, monkeypatch, to_valkey):
        turn_on_memoize_to_valkey(monkeypatch, to_valkey)

        @cache.memoize(engine="memcache", key="defs")
        @counted
        def defs():
            return ["a"]

        defs()
        cache.memoize_cache("memcache").delete("defs")
        defs()
        assert defs.__wrapped__.calls == 2


def stored(m, *args):
    """The (value, time) entry ``m`` keeps for ``args`` in Valkey, or None."""
    return (json_str := in_valkey(m.compute_key(args, {}))) and json.loads(json_str)


class TestValkeyCacheAdd:
    def test_adds_only_a_missing_key(self):
        assert cache.valkey_cache.add("k", 1) is True
        assert cache.valkey_cache.add("k", 2) is False
        assert in_valkey("k") == 1

    def test_expires(self):
        cache.valkey_cache.add("k", 1, expires=300)
        assert 0 < async_bridge.run(cache.valkey_cache.backend.get_expire("k")) <= 300

    def test_valkey_down_is_not_added(self, monkeypatch):
        backend = cashews.Cache()
        async_cache.setup(backend, "redis://127.0.0.1:1/")
        monkeypatch.setitem(vars(cache.valkey_cache), "backend", backend)
        assert cache.valkey_cache.add("k", 1) is False

    def test_on_the_bridge_thread_it_is_not_added(self):
        async def on_bridge():
            return cache.valkey_cache.add("k", 1)

        assert async_bridge.run(on_bridge()) is False
        assert in_valkey("k") is None


class TestMemcacheMemoizeValkey:
    def square_memoize(self, **kwargs):
        @counted
        def square(x):
            return x * x

        return cache.memcache_memoize(square, key_prefix="square", **kwargs)

    def test_off_by_default(self):
        m = self.square_memoize()
        assert m(3) == 9
        assert m.memcache.get(m.compute_key((3,), {}))
        assert stored(m, 3) is None

    @pytest.mark.parametrize("opt_in", ["setting", "engine"])
    def test_caches_in_valkey(self, request, opt_in):
        if opt_in == "setting":
            request.getfixturevalue("memoize_to_valkey")
        m = self.square_memoize(**({"engine": "valkey"} if opt_in == "engine" else {}))

        assert m(3) == 9
        assert m(3) == 9
        assert m.f.calls == 1
        assert stored(m, 3)[0] == 9
        assert m.memcache.get(m.compute_key((3,), {})) is None

    def test_values_round_trip_through_json_like_memcache(self):
        def f():
            return {"t": (1, 2), "n": None}

        on_memcache = cache.memcache_memoize(f, key_prefix="f")
        on_valkey = cache.memcache_memoize(f, key_prefix="f", engine="valkey")
        on_memcache()
        on_valkey()
        assert on_memcache.memcache_get((), {})[0] == on_valkey.memcache_get((), {})[0] == {"t": [1, 2], "n": None}

    def test_stale_value_is_served_and_refreshed_in_the_background(self):
        m = self.square_memoize(engine="valkey")
        m.memcache_set((4,), {}, 15, 0.0)

        assert m(4) == 15
        m.join_threads()
        assert m.stats.async_updates == 1
        assert stored(m, 4)[0] == 16
        assert in_valkey(m.compute_key((4,), {}) + "/flag") is None
        assert m.active_threads == {}

    def test_contended_refresh_leaves_the_flag_and_the_value(self):
        m = self.square_memoize(engine="valkey")
        flag = m.compute_key((4,), {}) + "/flag"
        cache.valkey_cache.add(flag, "another worker")

        m.update_async(4)
        m.join_threads()

        assert m.f.calls == 0
        assert in_valkey(flag) == "another worker"
        assert m.active_threads == {}

    def test_refresh_flag_expires(self):
        m = self.square_memoize(engine="valkey")
        flag = m.compute_key((4,), {}) + "/flag"
        expiries = []

        def square_seeing_flag(x):
            expiries.append(async_bridge.run(cache.valkey_cache.backend.get_expire(flag)))
            return x * x

        m.f = square_seeing_flag
        m.update_async(4)
        m.join_threads()
        assert 0 < expiries[0] <= cache.REFRESH_FLAG_SECS

    def test_delete_and_set_helpers_reach_valkey(self):
        m = self.square_memoize(engine="valkey")
        m(5)
        m.memcache_delete_by_args(5)
        assert stored(m, 5) is None

        m.memcache_set((5,), {}, 99, 1.0)
        assert m.memcache_get((5,), {}) == [99, 1.0]
        assert m(5) == 99

    def test_decided_at_call_time(self, monkeypatch):
        m = self.square_memoize()
        m(2)
        turn_on_memoize_to_valkey(monkeypatch)
        m(3)
        assert m.memcache.get(m.compute_key((2,), {}))
        assert stored(m, 3)[0] == 9

    def test_valkey_down_computes_each_time(self, monkeypatch):
        backend = cashews.Cache()
        async_cache.setup(backend, "redis://127.0.0.1:1/")
        monkeypatch.setitem(vars(cache.valkey_cache), "backend", backend)
        m = self.square_memoize(engine="valkey")

        assert m(6) == 36
        assert m(6) == 36
        assert m.f.calls == 2

        m.update_async(6)
        m.join_threads()
        assert m.f.calls == 2
        assert m.active_threads == {}

    def test_pd_org_query_is_in_valkey(self, monkeypatch):
        from openlibrary.plugins.openlibrary import pd  # noqa: PLC0415

        orgs = [{"identifier": "org1", "title": "Org 1"}]
        monkeypatch.setattr(pd, "make_pd_org_query", lambda: orgs)
        assert pd.cached_pd_org_query() == orgs
        assert json.loads(in_valkey("pd-org-query$"))[0] == orgs


class TestMemoizeTupleKeysToValkeySetting:
    def test_off_by_default(self):
        @cache.memoize(engine="memcache", key=lambda x: ("d" + x, "e"))
        def edition_count(x):
            return 3

        edition_count("/works/OL1W")
        assert in_memcache("d/works/OL1W") == {"e": 3}
        assert in_valkey("d/works/OL1W") is None
        assert cache.memoize_cache("memcache", tuple_key=True) is cache.memcache_cache

    def test_a_mem_url_stays_on_memcache(self, monkeypatch):
        monkeypatch.setattr(get_settings(), "memoize_tuple_keys_to_valkey", True)
        assert cache.memoize_cache("memcache", tuple_key=True) is cache.memcache_cache

    @pytest.mark.usefixtures("tuple_keys_to_valkey")
    def test_tuple_keys_share_one_valkey_entry_per_first_part(self):
        @cache.memoize(engine="memcache", key=lambda x: ("d" + x, "e"))
        @counted
        def edition_count(x):
            return 0

        @cache.memoize(engine="memcache", key=lambda x: ("d" + x, "l"))
        def lists(x):
            return ["/people/a/lists/OL1L"]

        assert edition_count("/works/OL1W") == 0
        assert edition_count("/works/OL1W") == 0
        assert edition_count.__wrapped__.calls == 1
        lists("/works/OL1W")
        assert in_valkey("d/works/OL1W") == {"e": 0, "l": ["/people/a/lists/OL1L"]}
        assert in_memcache("d/works/OL1W") is None

    @pytest.mark.usefixtures("tuple_keys_to_valkey")
    def test_values_round_trip_as_in_memcache(self, monkeypatch):
        # The shape of Thing._get_history_preview's value.
        preview = {"initial": [{"revision": 1, "created": "2026-01-01T00:00:00", "author": None, "changes": "[]"}], "recent": []}

        @cache.memoize(engine="memcache", key=lambda x: ("d" + x, "h"))
        def history(x):
            return preview

        history("/works/OL1W")
        monkeypatch.setattr(get_settings(), "memoize_tuple_keys_to_valkey", False)
        history("/works/OL1W")
        assert in_valkey("d/works/OL1W") == in_memcache("d/works/OL1W") == {"h": preview}

    @pytest.mark.usefixtures("tuple_keys_to_valkey")
    def test_expires_applies_to_the_entry(self):
        @cache.memoize(engine="memcache", key=lambda x: ("d" + x, "default-cover-id"), expires=60)
        def cover_id(x):
            return 7

        cover_id("/people/a/lists/OL1L")
        assert 0 < async_bridge.run(cache.valkey_cache.backend.get_expire("d/people/a/lists/OL1L")) <= 60

    @pytest.mark.usefixtures("tuple_keys_to_valkey")
    def test_string_keys_follow_their_own_setting(self):
        @cache.memoize(engine="memcache", key="square")
        def square(x):
            return x * x

        square(2)
        assert in_memcache("square-2") == 4
        assert in_valkey("square-2") is None

    @pytest.mark.usefixtures("tuple_keys_to_valkey")
    @pytest.mark.asyncio
    async def test_async_functions_follow_the_setting(self):
        @cache.memoize(engine="memcache", key=lambda x: ("d" + x, "e"))
        async def edition_count(x):
            return 3

        await edition_count("/works/OL1W")
        assert in_valkey("d/works/OL1W") == {"e": 3}
        assert in_memcache("d/works/OL1W") is None

    @pytest.mark.parametrize("to_valkey", [False, True])
    def test_a_delete_through_memoize_cache_invalidates_the_entry(self, monkeypatch, to_valkey):
        monkeypatch.setattr(get_settings(), "memoize_tuple_keys_to_valkey", to_valkey)
        use_valkey_url(monkeypatch)

        @cache.memoize(engine="memcache", key=lambda x: ("d" + x, "l"))
        @counted
        def lists(x):
            return []

        lists("/people/a")
        cache.memoize_cache("memcache", tuple_key=True).delete("d/people/a")
        lists("/people/a")
        assert lists.__wrapped__.calls == 2


class FakeValkey:
    """Stands in for the cashews backend: answers like an empty cache, or raises ``error`` the way cashews does."""

    def __init__(self):
        self.error: Exception | None = None
        self.calls = 0

    async def _answer(self, value):
        self.calls += 1
        if self.error:
            raise CacheBackendInteractionError from self.error
        return value

    def get(self, key):
        return self._answer(None)

    def set(self, key, value, expire=None, exist=None):
        return self._answer(True)

    def delete(self, key):
        return self._answer(True)

    def delete_many(self, *keys):
        return self._answer(None)

    def get_many(self, *keys):
        return self._answer((None,) * len(keys))

    def set_many(self, pairs, expire=None):
        return self._answer(None)


class TestSkipAfterFailure:
    vc = cache.valkey_cache

    @pytest.fixture
    def fake_valkey(self, monkeypatch):
        backend = FakeValkey()
        monkeypatch.setitem(vars(self.vc), "backend", backend)
        return backend

    @pytest.fixture
    def clock(self, monkeypatch):
        now = [1000.0]
        monkeypatch.setattr(cache.time, "monotonic", lambda: now[0])
        return now

    @pytest.mark.parametrize("error", [redis.exceptions.TimeoutError("Timeout reading"), redis.exceptions.ConnectionError("refused")])
    def test_a_hung_or_unreachable_valkey_is_skipped_for_a_while(self, fake_valkey, clock, error, caplog):
        fake_valkey.error = error
        assert self.vc.get("k") is None
        assert "skipping it for 10s" in caplog.text

        fake_valkey.error = None
        assert self.vc.get("k") is None
        assert self.vc.set("k", 1) is False
        assert self.vc.add("k", 1) is False
        assert self.vc.delete("k") is False
        self.vc.delete_multi(["k", "j"])
        assert self.vc.get_multi(["k"]) == {}
        self.vc.set_multi({"k": 1})
        assert fake_valkey.calls == 1

        clock[0] += cache.ValkeyCache.SKIP_SECS
        assert self.vc.set("k", 1) is True
        assert fake_valkey.calls == 2

    def test_other_errors_are_misses_without_skipping(self, fake_valkey, clock):
        fake_valkey.error = redis.exceptions.ResponseError("WRONGTYPE")
        assert self.vc.get("k") is None
        fake_valkey.error = None
        assert self.vc.set("k", 1) is True
        assert fake_valkey.calls == 2

    def test_an_unwrapped_pipeline_error_is_skipped_too(self, fake_valkey, clock, caplog):
        async def set_many(pairs, expire=None):
            raise redis.exceptions.ConnectionError("refused")

        fake_valkey.set_many = set_many
        self.vc.set_multi({"k": 1})
        assert "skipping it for 10s" in caplog.text
        assert self.vc.skip_until > clock[0]

    @pytest.mark.asyncio
    async def test_a_hung_valkey_is_skipped_on_the_serving_loop_too(self, monkeypatch, clock, caplog):
        backend = FakeValkey()
        backend.error = redis.exceptions.TimeoutError("Timeout reading")
        monkeypatch.setitem(vars(self.vc), "serving_backend", backend)
        assert await self.vc.get_multi_async(["k"]) == {}
        assert "skipping it for 10s" in caplog.text
        await self.vc.set_multi_async({"k": 1})
        assert backend.calls == 1

    def test_a_real_unreachable_valkey_is_skipped(self, monkeypatch):
        backend = cashews.Cache()
        async_cache.setup(backend, "redis://127.0.0.1:1/", suppress=False)
        monkeypatch.setitem(vars(self.vc), "backend", backend)
        assert self.vc.get("k") is None
        assert self.vc.skip_until > 0


def test_a_wrapped_redis_timeout_is_timed_as_a_timeout():
    def count(outcome):
        labels = {"server": server_timing._server, "call": "test-valkey", "outcome": outcome}
        return REGISTRY.get_sample_value("ol_backend_call_seconds_count", labels) or 0

    with pytest.raises(CacheBackendInteractionError), server_timing.timed("test-valkey"):
        raise CacheBackendInteractionError from redis.exceptions.TimeoutError()
    assert count("timeout") == 1
    assert count("error") == 0
