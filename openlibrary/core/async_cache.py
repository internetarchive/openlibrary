"""Async caches (cashews) for FastAPI code, so a cached route can stay ``@nonblocking``.

``cache`` is shared: an in-process "mem://" cache until ``configure()`` points it at the ``async_cache_url``
setting, which is Valkey in Kubernetes. Processes outside Kubernetes can't reach Valkey, so anything they read,
write or invalidate stays in memcached (``openlibrary.core.cache``).

``local_cache`` is always in-process: enough for a value that few processes use and that is cheap to compute
once per process. It can also go on top of ``cache``, to keep a value served while Valkey is unreachable.

In ``cache``, give each value a key like ``<area>:<name>:v<N>`` and bump N when its shape changes, because values
outlive a deploy. ``local_cache`` starts empty in every process, so cashews' default key (the function's module
and name, and its arguments) is fine. Valkey evicts and restarts empty, so a cached function must be safe to
recompute at any time.
"""

from typing import Any
from urllib.parse import parse_qsl, urlsplit

from cashews import Cache

cache = Cache()
cache.setup("mem://")

local_cache = Cache()
local_cache.setup("mem://")

# Each applies unless the URL's query string sets it.
REDIS_DEFAULTS: dict[str, Any] = {
    # Not lower: a busy event loop can be slow to read a reply, and a timeout reads as a miss and a recompute.
    "socket_timeout": 1,
    "socket_connect_timeout": 0.25,
    # cashews' default pool of 10 makes concurrent requests in a process queue for a connection.
    "max_connections": 50,
    # Seconds to wait for a free connection, instead of cashews' 10.
    "wait_for_connection_timeout": 1,
}


def redis_options(url: str) -> dict[str, Any]:
    """The ``REDIS_DEFAULTS`` that ``url`` doesn't set, or none if it isn't a Redis/Valkey URL."""
    parts = urlsplit(url)
    if parts.scheme not in ("redis", "rediss"):
        return {}
    given = {name.lower() for name, _ in parse_qsl(parts.query)}
    return {name: value for name, value in REDIS_DEFAULTS.items() if name not in given}


def configure(url: str) -> None:
    """Point ``cache`` at ``url``, e.g. "redis://ol-valkey:6379/". Call it before the first request; it connects lazily."""
    cache.setup(url, **redis_options(url))


async def close() -> None:
    await cache.close()
