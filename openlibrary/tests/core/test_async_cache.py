import asyncio

import pytest

from openlibrary.core import async_cache
from openlibrary.utils import server_timing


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


@pytest.fixture
def quick_lock_timeout(monkeypatch):
    monkeypatch.setattr(async_cache, "LOCK_WAIT_SECONDS", 0.1, raising=False)


@pytest.mark.asyncio
async def test_a_lock_nobody_releases_does_not_block_callers(quick_lock_timeout):
    calls = 0

    @async_cache.cache(ttl="1h", key="orphaned", lock=True, lock_check_interval=0.01)
    async def compute():
        nonlocal calls
        calls += 1
        return "value"

    await async_cache.cache.clear()
    await async_cache.cache.set_lock("lock:orphaned", "a holder that died", expire=3600)
    async with asyncio.timeout(2):
        assert await asyncio.gather(*(compute() for _ in range(5))) == ["value"] * 5
        assert await compute() == "value"
    assert calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["value", None])
async def test_a_cached_value_is_returned_without_waiting_for_the_lock(value):
    @async_cache.cache(ttl="1h", key="cached:{thing}", lock=True)
    async def compute(thing):
        return value

    await async_cache.cache.clear()
    await compute("a")
    await async_cache.cache.set_lock("lock:cached:a", "a holder that died", expire=3600)
    async with asyncio.timeout(1):
        assert await compute("a") == value


@pytest.mark.asyncio
async def test_a_lock_expires_long_before_the_value_it_guards():
    @async_cache.cache(ttl="1h", key="leased", lock=True)
    async def compute():
        return await async_cache.cache.get_expire("lock:leased")

    await async_cache.cache.clear()
    assert 0 < await compute() <= 60
    assert not await async_cache.cache.exists("lock:leased")


@pytest.mark.asyncio
async def test_a_failing_call_releases_its_lock():
    @async_cache.cache(ttl="1h", key="failing", lock=True)
    async def compute():
        raise ValueError("source down")

    await async_cache.cache.clear()
    with pytest.raises(ValueError, match="source down"):
        await compute()
    assert not await async_cache.cache.exists("lock:failing")


@pytest.mark.asyncio
async def test_one_caller_computes_at_a_time_while_the_lock_works():
    """Two functions with one key stand in for two processes, which don't share cashews' in-process deduplication."""
    calls = 0

    def process():
        @async_cache.cache(ttl="1h", key="shared", lock=True, lock_check_interval=0.01)
        async def compute():
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.05)
            return "value"

        return compute

    await async_cache.cache.clear()
    assert await asyncio.gather(process()(), process()()) == ["value"] * 2
    assert calls == 1
