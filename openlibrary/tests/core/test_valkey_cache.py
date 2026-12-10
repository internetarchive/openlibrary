import cashews
import pytest

from openlibrary.core import async_cache, cache
from openlibrary.settings import get_settings
from openlibrary.utils.async_utils import async_bridge


def in_valkey(key):
    return cache.valkey_cache.get(key)


def in_memcache(key):
    return cache.memcache_cache.get(key)


@pytest.fixture
def memoize_to_valkey(monkeypatch):
    monkeypatch.setattr(get_settings(), "memoize_to_valkey", True)


def counted(f):
    def wrapper(*args, **kwargs):
        wrapper.calls += 1
        return f(*args, **kwargs)

    wrapper.calls = 0
    return wrapper


class TestValkeyCache:
    def test_get_set_add_delete(self):
        vc = cache.valkey_cache
        assert vc.get("k") is None
        assert vc.set("k", {"a": [1, 2]}) is True
        assert vc.get("k") == {"a": [1, 2]}
        assert vc.add("k", "other") is False
        assert vc.add("k2", "new") is True
        assert vc.get("k2") == "new"
        assert vc.delete("k") is True
        assert vc.get("k") is None

    def test_multi(self):
        vc = cache.valkey_cache
        vc.set_multi({"a": 1, "b": [2]})
        assert vc.get_multi(["a", "b", "missing"]) == {"a": 1, "b": [2]}
        vc.delete_multi(["a", "b"])
        assert vc.get_multi(["a", "b"]) == {}

    def test_values_round_trip_through_json_like_memcache(self):
        value = {"t": (1, 2), "n": None}
        cache.valkey_cache.set("k", value)
        cache.memcache_cache.set("k", value)
        assert in_valkey("k") == in_memcache("k") == {"t": [1, 2], "n": None}

    def test_set_expires(self):
        cache.valkey_cache.set("k", 1, expires=300)
        assert 0 < async_bridge.run(cache.valkey_cache.backend.get_expire("k")) <= 300

    def test_tuple_keys_are_refused(self):
        with pytest.raises(TypeError, match="strings"):
            cache.valkey_cache.get(("d/people/x", "l"))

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
        monkeypatch.setattr(get_settings(), "async_cache_url", "redis://127.0.0.1:1/?socket_timeout=0.5")
        backend = cache.valkey_cache.backend
        redis_backend = backend._get_backend("")
        assert redis_backend._kwargs["socket_timeout"] == 0.5
        assert redis_backend._kwargs["max_connections"] == async_cache.REDIS_DEFAULTS["max_connections"]
        assert backend._middlewares[redis_backend._id] == (async_cache._timed_command,)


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

    @pytest.mark.usefixtures("memoize_to_valkey")
    @pytest.mark.asyncio
    async def test_async_functions_stay_on_memcache(self):
        @cache.memoize(engine="memcache", key="asquare")
        async def asquare(x):
            return x * x

        await asquare(3)
        assert in_memcache("asquare-3") == 9
        assert in_valkey("asquare-3") is None

    def test_decided_at_call_time(self, monkeypatch):
        @cache.memoize(engine="memcache", key="square")
        def square(x):
            return x * x

        square(2)
        monkeypatch.setattr(get_settings(), "memoize_to_valkey", True)
        square(3)
        assert in_memcache("square-2") == 4
        assert in_valkey("square-3") == 9

    def test_scripts_without_settings_stay_on_memcache(self, monkeypatch):
        monkeypatch.setattr("openlibrary.settings._settings", None)
        assert cache.memoize_cache("memcache") is cache.memcache_cache


class TestMemoizeCache:
    @pytest.mark.parametrize(
        ("engine", "to_valkey", "expected"),
        [
            ("memcache", False, "memcache_cache"),
            ("memcache", True, "valkey_cache"),
            ("valkey", False, "valkey_cache"),
            ("memory", True, "memory_cache"),
        ],
    )
    def test_picks_the_cache_memoize_reads(self, monkeypatch, engine, to_valkey, expected):
        monkeypatch.setattr(get_settings(), "memoize_to_valkey", to_valkey)
        assert cache.memoize_cache(engine) is getattr(cache, expected)

    @pytest.mark.parametrize("to_valkey", [False, True])
    def test_a_delete_through_it_invalidates_the_entry(self, monkeypatch, to_valkey):
        monkeypatch.setattr(get_settings(), "memoize_to_valkey", to_valkey)

        @cache.memoize(engine="memcache", key="defs")
        @counted
        def defs():
            return ["a"]

        defs()
        cache.memoize_cache("memcache").delete("defs")
        defs()
        assert defs.__wrapped__.calls == 2
