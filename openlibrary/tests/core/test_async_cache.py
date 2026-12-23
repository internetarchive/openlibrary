import asyncio

import pytest

from openlibrary.core import async_cache
from openlibrary.utils import server_timing
from openlibrary.utils.async_utils import async_bridge


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("mem://", {}),
        ("redis://ol-valkey:6379/", async_cache.REDIS_DEFAULTS),
        ("rediss://ol-valkey:6379/", async_cache.REDIS_DEFAULTS),
        (
            "redis://ol-valkey:6379/?socket_timeout=0.5&MAX_CONNECTIONS=5",
            {"socket_connect_timeout": 0.25, "wait_for_connection_timeout": 1},
        ),
    ],
)
def test_redis_options_fill_only_what_the_url_leaves_out(url, expected):
    assert async_cache.redis_options(url) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    ["", "?socket_timeout=0.5&socket_connect_timeout=0.25&max_connections=5&wait_for_connection_timeout=1"],
)
async def test_valkey_commands_are_timed_even_when_it_is_down(query):
    def valkey_calls() -> float:
        return server_timing.CALL_SECONDS.labels(server_timing._server, "valkey", "ok")._sum.get()

    # Nothing listens on port 1: the command fails at once, and cashews reads that as a miss.
    async_cache.configure(f"redis://127.0.0.1:1/{query}")
    try:
        before = valkey_calls()
        assert await async_cache.cache.get("k") is None
        assert valkey_calls() > before
    finally:
        async_cache.configure("mem://")


@pytest.mark.asyncio
async def test_valkey_is_used_only_on_the_loop_that_configured_it():
    async_cache.configure("redis://127.0.0.1:1/")
    try:
        assert async_cache.is_valkey_here()
        assert not await asyncio.to_thread(lambda: asyncio.run(_is_valkey_here()))
    finally:
        async_cache.configure("mem://")
    assert not async_cache.is_valkey_here()


async def _is_valkey_here() -> bool:
    return async_cache.is_valkey_here()


async def _on_the_bridge(func, *args):
    return await asyncio.to_thread(lambda: async_bridge.run(func(*args)))


@pytest.mark.asyncio
@pytest.mark.parametrize("decorator", ["simple", "early"])
async def test_two_loops_can_call_a_cached_function_at_once(decorator):
    """cashews makes concurrent calls share one asyncio.Task, which only its own loop can await."""
    cache = async_cache.LoopSafeCache()

    @(cache.early(ttl="1h", early_ttl="30m") if decorator == "early" else cache(ttl="1h"))
    async def double(n):
        await asyncio.sleep(0.05)
        return n * 2

    assert await asyncio.gather(*(f for _ in range(5) for f in (double(4), _on_the_bridge(double, 4)))) == [8] * 10


@pytest.mark.asyncio
async def test_loops_share_an_in_memory_cache():
    cache = async_cache.LoopSafeCache()
    calls = []

    @cache(ttl="1h")
    async def double(n):
        calls.append(n)
        return n * 2

    assert await double(4) == 8
    assert await _on_the_bridge(double, 4) == 8
    assert calls == [4]
    await cache.set("k", 1)
    assert await _on_the_bridge(cache.get, "k") == 1


@pytest.mark.asyncio
async def test_each_loop_gets_its_own_valkey_client():
    cache = async_cache.LoopSafeCache()
    cache.setup("redis://127.0.0.1:1/")

    async def current():
        return cache._for_this_loop()

    here = await current()
    bridge = await _on_the_bridge(current)
    assert here is not bridge
    assert await current() is here
    assert await _on_the_bridge(current) is bridge


@pytest.mark.asyncio
async def test_a_decorated_function_follows_setup():
    """Functions are decorated at import, before configure() names the real URL."""
    cache = async_cache.LoopSafeCache()
    calls = []

    @cache(ttl="1h")
    async def double(n):
        calls.append(n)
        return n * 2

    await double(4)
    cache.setup("mem://")
    await double(4)
    await double(4)
    assert calls == [4, 4]


def test_configure_without_a_running_loop():
    """web.py has no serving loop; its cached functions run on async_bridge's."""
    async_cache.configure("redis://127.0.0.1:1/")
    try:
        assert async_bridge.run(_is_valkey_here()) is False
        assert async_bridge.run(_get("k")) is None
    finally:
        async_cache.configure("mem://")


async def _get(key):
    return await async_cache.cache.get(key)
