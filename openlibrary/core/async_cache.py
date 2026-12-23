"""Async caches (cashews) for FastAPI code, so a cached route can stay ``@nonblocking``.

``cache`` uses the configured Valkey URL or a process-local backend.

``local_cache`` is always in-process: enough for a value that few processes use and that is cheap to compute
once per process. It can also go on top of ``cache``, to keep a value served while Valkey is unreachable.

cashews' default key (the function's module and name, and its arguments) is fine; set one only when other code
must name it, e.g. to delete it. Values in ``cache`` outlive a deploy, so change the key when a cached value's
shape changes. Valkey evicts and restarts empty, so a cached function must be safe to recompute at any time.

To serve a stale value while one caller refreshes it, use ``cache.early``. It doesn't coordinate processes when
nothing is cached, so if every pod computing a new key at once would be a problem, stack a locked cache under it::

    @cache.early(ttl="7d", early_ttl="1d")
    @cache(ttl="1m", lock=True, lock_check_interval=0.2)
    async def get_thing(thing_id: str) -> dict: ...

The lower one runs only when ``early`` calls through, so cache hits don't lock. Its ``ttl`` is how long waiters can
read the result, and how long the lock lasts if its holder dies, so keep it longer than the call takes and far
shorter than ``early_ttl``, or a refresh returns the old value. Without ``lock_check_interval`` waiters poll Valkey
continuously. Raise on failure rather than returning a placeholder, which would be cached.
"""

import asyncio
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from cashews import Cache

from openlibrary.utils import server_timing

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


def is_redis_url(url: str) -> bool:
    """Whether ``url`` names a Redis/Valkey server, which every process can share, rather than e.g. "mem://"."""
    return urlsplit(url).scheme in ("redis", "rediss")


def redis_options(url: str) -> dict[str, Any]:
    """The ``REDIS_DEFAULTS`` that ``url`` doesn't set, or none if it isn't a Redis/Valkey URL."""
    if not is_redis_url(url):
        return {}
    given = {name.lower() for name, _ in parse_qsl(urlsplit(url).query)}
    return {name: value for name, value in REDIS_DEFAULTS.items() if name not in given}


async def _timed_command(call, cmd, backend, *args, **kwargs):
    """A cashews middleware: time each command as ``valkey`` in Server-Timing and ``ol_backend_call_seconds``."""
    with server_timing.timed("valkey"):
        return await call(*args, **kwargs)


def setup(target: Cache, url: str, *, suppress: bool = True) -> None:
    """Point ``target`` at ``url`` with Open Library's Redis defaults and command timing. It connects lazily.

    :param suppress: whether a failed Redis command reads as a miss; if not, it raises ``CacheBackendInteractionError``
    """
    if not is_redis_url(url):
        target.setup(url)
        return
    target.setup(url, middlewares=(_timed_command,), suppress=suppress, **redis_options(url))


# The loop configure() pointed ``cache`` at Valkey on.
_valkey_loop: asyncio.AbstractEventLoop | None = None


def configure(url: str) -> None:
    """Point ``cache`` at ``url``, e.g. "redis://ol-valkey:6379/". Call it on the loop that serves requests, before
    the first one; it connects lazily."""
    global _valkey_loop
    setup(cache, url)
    _valkey_loop = asyncio.get_running_loop() if is_redis_url(url) else None


def is_valkey_here() -> bool:
    """Whether ``cache`` is Valkey and the running loop may use it.

    A Redis client's connections belong to one event loop, so only the loop ``configure()`` ran on uses ``cache``'s
    Valkey; code on any other, e.g. ``async_bridge``'s, must reach Valkey some other way.
    """
    return asyncio.get_running_loop() is _valkey_loop
