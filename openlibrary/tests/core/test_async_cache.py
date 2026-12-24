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
