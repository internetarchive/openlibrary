import pytest

from openlibrary.core import async_cache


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
