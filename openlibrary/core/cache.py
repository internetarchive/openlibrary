"""Caching utilities."""

import asyncio
import contextlib
import functools
import hashlib
import inspect
import json
import logging
import random
import string
import threading
import time
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any, Literal, ParamSpec, TypeVar, cast

import cashews
import memcache
import redis.exceptions
import web
from cashews.exceptions import CacheBackendInteractionError

from infogami import config
from infogami.infobase.client import Nothing
from infogami.utils import stats
from openlibrary.core import async_cache
from openlibrary.core.helpers import NothingEncoder
from openlibrary.settings import Settings, get_settings
from openlibrary.utils import olmemcache
from openlibrary.utils.async_utils import async_bridge, cache_per_event_loop
from openlibrary.utils.dateutil import MINUTE_SECS

__all__ = [
    "Cache",
    "MemcacheCache",
    "MemoryCache",
    "ValkeyCache",
    "get_memcache",
    "in_shared_cache",
    "memcache_memoize",
    "memoize",
    "memoize_cache",
    "shared_cache",
    "shared_get_multi",
    "shared_set_multi",
    "wait_for_background_tasks",
]

DEFAULT_CACHE_LIFETIME = 2 * MINUTE_SECS
# A refresh that takes longer than this may run twice at once.
REFRESH_FLAG_SECS = 5 * MINUTE_SECS

logger = logging.getLogger("openlibrary.cache")


@cache_per_event_loop
def _background_tasks() -> set[asyncio.Task[None]]:
    """Keep refresh tasks alive without letting another loop await them."""
    return set()


async def wait_for_background_tasks() -> None:
    """Waits for all in-flight background refresh tasks to complete. Primarily used in tests."""
    tasks = _background_tasks()
    while tasks:
        await asyncio.gather(*list(tasks), return_exceptions=True)


P = ParamSpec("P")
T = TypeVar("T")


class memcache_memoize[**P, T]:
    """Memoizes a function, caching its return values in memcached for each input.

    After the timeout, a new thread is spawned to update the value and the old
    value is used while the update is in progress.

    This expects that both the args and return value are json encodable.

    This uses the memcache servers specified in the configuration, or ``valkey_cache`` when ``engine`` is "valkey"
    or the ``memoize_to_valkey`` setting is on with a Valkey ``async_cache_url``.

    :param f: function to be memozied
    :param key_prefix: key prefix used in memcache to store memoized results. A random value will be used if not specified.
    :param servers: list of  memcached servers, each specified as "ip:port"
    :param timeout: timeout in seconds after which the return value must be updated
    :param prethread: Function to call on the new thread to set it up
    :param engine: "valkey" to keep the entries in ``valkey_cache`` whatever the ``memoize_to_valkey`` setting says
    """

    def __init__(
        self,
        f: Callable[P, T],
        key_prefix: str | None = None,
        timeout: int = MINUTE_SECS,
        prethread: Callable[[], None] | None = None,
        hash_args: bool = False,
        engine: Literal["memcache", "valkey"] = "memcache",
    ):
        """Creates a new memoized function for ``f``."""
        self.f: Callable[P, T] = f
        self.key_prefix = key_prefix or self._generate_key_prefix()
        self.timeout = timeout

        self._memcache: memcache.Client | None = None

        self.stats = web.storage(calls=0, hits=0, updates=0, async_updates=0)
        self.active_threads: dict[str, threading.Thread] = {}
        self.prethread = prethread
        self.hash_args = hash_args
        self.engine = engine

    @property
    def memcache(self) -> memcache.Client:
        if self._memcache is None:
            servers = config.get("memcache_servers")
            if servers:
                self._memcache = memcache.Client(servers)
            else:
                web.debug("Could not find memcache_servers in the configuration. Used dummy memcache.")
                from pymemcache.test.utils import MockMemcacheClient

                self._memcache = MockMemcacheClient()

        return self._memcache

    @property
    def _cache(self):
        """Where the entries and refresh flags live, decided at each call like ``memoize_cache``."""
        if self.engine == "valkey" or memoize_cache("memcache") is valkey_cache:
            return valkey_cache
        return self.memcache

    def _generate_key_prefix(self) -> str:
        try:
            prefix = self.f.__name__ + "_"
        except AttributeError, TypeError:
            prefix = ""

        return prefix + self._random_string(10)

    def _random_string(self, n: int) -> str:
        chars = string.ascii_letters + string.digits
        return "".join(random.choice(chars) for i in range(n))

    def __call__(self, *args: P.args, **kw: P.kwargs) -> T:
        """Memoized function call.

        Returns the cached value when available. Computes and adds the result
        to memcache when not available. Updates asynchronously after timeout.
        """

        self.stats.calls += 1

        value_time = self.memcache_get(args, kw)

        if value_time is None:
            self.stats.updates += 1
            value, t = self.update(*args, **kw)
        else:
            self.stats.hits += 1

            value, t = value_time
            if t + self.timeout < time.time():
                self.stats.async_updates += 1
                self.update_async(*args, **kw)

        return value

    async def call_many_async(
        self,
        args_list: list[tuple],
        f_async: Callable[..., Awaitable[T]],
        max_concurrency: int = 10,
    ) -> list[T]:
        """Like ``[self(*args) for args in args_list]``, without blocking the event loop.

        ``f_async`` must be an async version of ``self.f``: it is awaited for each cache miss,
        at most ``max_concurrency`` at a time, and its results go into the same cache entries
        that ``self(...)`` reads and writes, so sync and async callers share one cache.
        Reads and writes are batched per call (offloaded to a worker thread unless Valkey
        is already bound to this event loop). As with ``self(...)``, a value older than
        ``self.timeout`` is returned as-is and refreshed in the background.
        Unexpected computation failures propagate after unfinished siblings are
        cancelled and awaited; this generic helper does not cache error placeholders.
        """
        if max_concurrency < 1:
            raise ValueError(f"max_concurrency must be at least 1, got {max_concurrency}")

        self.stats.calls += len(args_list)
        if not args_list:
            return []

        cached = await self._get_multi_async(args_list)
        semaphore = asyncio.Semaphore(max_concurrency)

        async def compute(args: tuple) -> tuple[tuple, T]:
            async with semaphore:
                return args, await f_async(*args)

        num_hits = sum(1 for args in args_list if args in cached)
        self.stats.hits += num_hits
        self.stats.updates += len(args_list) - num_hits

        misses = list(dict.fromkeys(args for args in args_list if args not in cached))
        computed: dict[tuple, T] = {}
        if misses:
            miss_tasks = [asyncio.create_task(compute(args)) for args in misses]
            try:
                computed_items = await asyncio.gather(*miss_tasks)
            except BaseException:
                # gather propagates failures without stopping siblings. Finish their
                # cancellation before returning control to the failed caller.
                for miss_task in miss_tasks:
                    miss_task.cancel()
                await asyncio.gather(*miss_tasks, return_exceptions=True)
                raise
            computed = dict(computed_items)
            now = time.time()
            await self._set_multi_async({args: (val, now) for args, val in computed.items()})

        stale = [args for args in dict.fromkeys(args_list) if args in cached and cached[args][1] + self.timeout < time.time()]
        if stale:
            self.stats.async_updates += sum(1 for args in args_list if args in cached and cached[args][1] + self.timeout < time.time())
            task = asyncio.create_task(self._refresh_async(stale, f_async, semaphore))
            background_tasks = _background_tasks()
            background_tasks.add(task)
            task.add_done_callback(background_tasks.discard)

        return [computed[args] if args in computed else cached[args][0] for args in args_list]

    async def _refresh_async(
        self,
        args_list: list[tuple],
        f_async: Callable[..., Awaitable[T]],
        semaphore: asyncio.Semaphore,
    ) -> None:
        """Recomputes stale values, skipping any another worker is already recomputing (same flag as ``update_async``)."""

        async def refresh_one(args: tuple) -> None:
            flag = self.compute_key(args, {}) + "/flag"
            flag_acquired = False
            add_task: asyncio.Task[bool] | None = None
            try:
                async with semaphore:
                    add_task = asyncio.create_task(asyncio.to_thread(self._memcache_add_flag, flag))
                    try:
                        flag_acquired = await asyncio.shield(add_task)
                    except asyncio.CancelledError:
                        with contextlib.suppress(asyncio.CancelledError):
                            flag_acquired = await asyncio.shield(add_task)
                        raise

                    if not flag_acquired:
                        return
                    value = await f_async(*args)
                    now = time.time()
                    set_task = asyncio.create_task(self._set_multi_async({args: (value, now)}))
                    try:
                        await asyncio.shield(set_task)
                    except asyncio.CancelledError:
                        with contextlib.suppress(asyncio.CancelledError):
                            await asyncio.shield(set_task)
                        raise
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Error refreshing stale cache entry for %s", args)
            finally:
                if flag_acquired:
                    await asyncio.shield(asyncio.to_thread(self._memcache_delete_flag, flag))

        await asyncio.gather(*(refresh_one(args) for args in args_list), return_exceptions=True)

    def _memcache_add_flag(self, flag: str) -> bool:
        try:
            cache = self._cache
            # Valkey keeps a flag until it expires: one left by a killed worker must not stop refreshes for good.
            added = cache.add(flag, "true", REFRESH_FLAG_SECS) if cache is valkey_cache else cache.add(flag, "true")
            return bool(added)
        except Exception:
            logger.exception("cache add failed for flag %s", flag)
            return False

    def _memcache_delete_flag(self, flag: str) -> None:
        try:
            self._cache.delete(flag)
        except Exception:
            logger.exception("cache delete failed for flag %s", flag)

    async def _get_multi_async(self, args_list: list[tuple]) -> dict[tuple, tuple[T, float]]:
        if self._cache is valkey_cache and async_cache.is_valkey_here():
            keys = {self.compute_key(args, {}): args for args in args_list}
            found = {}
            stats.begin("memcache.get_multi")
            try:
                found = await valkey_cache.get_multi_async(list(keys))
            except Exception:
                logger.exception("cache get_multi_async failed; treating all keys as misses")
                return {}
            finally:
                stats.end(hit=bool(found))
            return self._decode_multi(keys, found)
        return await asyncio.to_thread(self._memcache_get_multi, args_list)

    async def _set_multi_async(self, values: dict[tuple, tuple[T, float]]) -> None:
        if not values:
            return
        if self._cache is valkey_cache and async_cache.is_valkey_here():
            mapping = self._encode_multi(values)
            stats.begin("memcache.set_multi")
            try:
                await valkey_cache.set_multi_async(mapping)
            except Exception:
                logger.exception("cache set_multi_async failed; returning fetched data anyway")
            finally:
                stats.end()
            return
        await asyncio.to_thread(self._memcache_set_multi, values)

    def _encode_multi(self, values: dict[tuple, tuple[T, float]]) -> dict[str, str]:
        return {self.compute_key(args, {}): self.json_encode([value, t]) for args, (value, t) in values.items()}

    def _decode_multi(self, keys: dict[str, tuple], found: dict[str, Any]) -> dict[tuple, tuple[T, float]]:
        result: dict[tuple, tuple[T, float]] = {}
        for key, raw in found.items():
            if not raw or key not in keys:
                continue
            args = keys[key]
            try:
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8")
                loaded = json.loads(raw)
                if isinstance(loaded, (list, tuple)) and len(loaded) == 2 and isinstance(loaded[1], (int, float)):
                    result[args] = (loaded[0], float(loaded[1]))
                else:
                    logger.warning("Malformed cache envelope for key %s; treating as miss", key)
            except Exception:
                logger.warning("Failed to decode cached data for key %s; treating as miss", key, exc_info=True)
        return result

    def _memcache_get_multi(self, args_list: list[tuple]) -> dict[tuple, tuple[T, float]]:
        """The cached (value, time) for each of ``args_list`` found in ``self._cache``, in one round trip."""
        keys = {self.compute_key(args, {}): args for args in args_list}
        found = {}
        stats.begin("memcache.get_multi")
        try:
            found = self._cache.get_multi(list(keys))
        except Exception:
            logger.exception("cache get_multi failed; treating all keys as misses")
            return {}
        finally:
            stats.end(hit=bool(found))
        return self._decode_multi(keys, found)

    def _memcache_set_multi(self, values: dict[tuple, tuple[T, float]]) -> None:
        if not values:
            return
        mapping = self._encode_multi(values)
        stats.begin("memcache.set_multi")
        try:
            failed_keys = self._cache.set_multi(mapping)
            if failed_keys:
                logger.warning("cache set_multi could not set keys: %s", failed_keys)
        except Exception:
            logger.exception("cache set_multi failed; returning fetched data anyway")
        finally:
            stats.end()

    def update_async(self, *args: P.args, **kw: P.kwargs) -> None:
        """Starts the update process asynchronously."""
        t = threading.Thread(target=self._update_async_worker, args=args, kwargs=kw)
        self.active_threads[t.name] = t
        t.start()

    def _update_async_worker(self, *args: P.args, **kw: P.kwargs) -> None:
        key = self.compute_key(args, kw) + "/flag"
        flags = self._cache

        # Valkey keeps a flag until it expires: one left by a killed worker must not stop refreshes for good.
        added = flags.add(key, "true", REFRESH_FLAG_SECS) if flags is valkey_cache else flags.add(key, "true")
        if not added:
            # already somebody else is computing this value.
            self.active_threads.pop(threading.current_thread().name, None)
            return

        try:
            if self.prethread:
                self.prethread()
            self.update(*args, **kw)
        finally:
            # Remove current thread from active threads
            self.active_threads.pop(threading.current_thread().name, None)

            # remove the flag
            flags.delete(key)

    def update(self, *args: P.args, **kw: P.kwargs) -> tuple[T, float]:
        """Computes the value and adds it to memcache.

        Returns the computed value.
        """
        value = self.f(*args, **kw)
        t = time.time()

        self.memcache_set(args, kw, value, t)
        return value, t

    def join_threads(self) -> None:
        """Waits for all active threads to finish.

        Used only in testing.
        """
        for name, thread in list(self.active_threads.items()):
            thread.join()

    def encode_args(self, args: tuple, kw: dict | None = None) -> str:
        """Encodes arguments to construct the memcache key."""
        kw = kw or {}

        # strip [ and ] from key
        a = self.json_encode(list(args))[1:-1]

        if kw:
            a = a + "-" + self.json_encode(kw)
        if self.hash_args:
            return f"{hashlib.md5(a.encode('utf-8')).hexdigest()}"
        return a

    def compute_key(self, args: tuple, kw: dict) -> str:
        """Computes memcache key for storing result of function call with given arguments."""
        key = self.key_prefix + "$" + self.encode_args(args, kw)
        return key.replace(" ", "_")  # XXX: temporary fix to handle spaces in the arguments

    def json_encode(self, value: Any) -> str:
        """json.dumps without extra spaces.

        memcache doesn't like spaces in the key.
        """
        return json.dumps(
            [] if isinstance(value, Nothing) else value,
            separators=(",", ":"),
            cls=NothingEncoder,
        )

    def memcache_set(self, args: tuple, kw: dict, value: T, time: float) -> None:
        """Adds value and time to memcache. Key is computed from the arguments."""
        key = self.compute_key(args, kw)
        json_data = self.json_encode([value, time])

        stats.begin("memcache.set", key=key)
        self._cache.set(key, json_data)
        stats.end()

    def memcache_delete(self, args: tuple, kw: dict) -> None:
        key = self.compute_key(args, kw)
        stats.begin("memcache.delete", key=key)
        self._cache.delete(key)
        stats.end()

    def memcache_delete_by_args(self, *args, **kw):
        """A helper method to let you pass in arguments normally instead of as a tuple and dict"""
        self.memcache_delete(args, kw)

    def memcache_get(self, args: tuple, kw: dict) -> tuple[T, float] | None:
        """Reads the value from memcache. Key is computed from the arguments.

        Returns (value, time) when the value is available, None otherwise.
        """
        key = self.compute_key(args, kw)
        stats.begin("memcache.get", key=key)
        json_str = cast(str, self._cache.get(key))
        stats.end(hit=bool(json_str))

        if json_str:
            # 5. We must `cast` here. JSON serialization erases types,
            # so we are telling the type checker to trust us that the
            # deserialized object matches our generic type T.
            return cast(tuple[T, float], json.loads(json_str))
        else:
            return None


####


class Cache:
    """Cache interface."""

    def get(self, key):
        """Returns the value for given key. Returns None if that key is not present in the cache."""
        raise NotImplementedError

    def set(self, key, value, expires=0):
        """Sets a value in the cache.
        If expires is non-zero, the cache may delete that entry from the cache after expiry.
        The implementation can choose to ignore the expires argument.
        """
        raise NotImplementedError

    def add(self, key, value, expires=0):
        """Adds a new entry in the cache. Nothing is done if there is already an entry with the same key.

        Returns True if a new entry is added to the cache.
        """
        raise NotImplementedError

    def delete(self, key):
        """Deletes an entry from the cache. No error is raised if there is no entry in present in the cache with that key.

        Returns True if the key is deleted.
        """
        raise NotImplementedError

    def get_multi(self, keys: list[str]) -> dict[str, Any]:
        """Returns the values of the keys that are present, by key."""
        raise NotImplementedError

    def set_multi(self, mapping: dict[str, Any], expires=0):
        raise NotImplementedError


class MemoryCache(Cache):
    """Cache implementation in memory.

    Note: expires is ignored. Values stay until deleted or cleared.
    Use MemcacheCache if you need expiration.
    """

    def __init__(self):
        self.d = {}

    def get(self, key):
        return self.d.get(key)

    def set(self, key, value, expires=0):
        self.d[key] = value

    def add(self, key, value, expires=0):
        return self.d.setdefault(key, value) is value

    def delete(self, key):
        return self.d.pop(key, None) is not None

    def clear(self):
        self.d.clear()


class MemcacheCache(Cache):
    """Cache implementation using memcache.

    The values are json-encoded before adding to memcache and json-decoded on get.

    Expects that the memcache servers are specified in web.config.memcache_servers.
    """

    @functools.cached_property
    def memcache(self):
        if servers := config.get("memcache_servers", None):
            return olmemcache.Client(servers)
        else:
            web.debug("Could not find memcache_servers in the configuration. Used dummy memcache.")
            from pymemcache.test.utils import MockMemcacheClient

            return MockMemcacheClient()

    def _encode_key(self, key: str) -> str:
        return cast(str, web.safestr(key))

    def get(self, key: str) -> Any:
        key = self._encode_key(key)
        stats.begin("memcache.get", key=key)
        value = self.memcache.get(key)
        stats.end(hit=value is not None)
        return value and json.loads(value)

    def get_multi(self, keys: list[str]) -> dict[str, Any]:
        keys = [self._encode_key(k) for k in keys]
        stats.begin("memcache.get_multi")
        d = self.memcache.get_multi(keys)
        stats.end(hit=bool(d))
        return {k: json.loads(v) for k, v in d.items()}

    def set_multi(self, mapping: dict[str, Any], expires=0):
        mapping = {self._encode_key(k): json.dumps(v) for k, v in mapping.items()}
        stats.begin("memcache.set_multi")
        d = self.memcache.set_multi(mapping, expires)
        stats.end()
        return d

    def set(self, key: str, value: Any, expires=0):
        key = cast(str, web.safestr(key))
        value = json.dumps(value)
        stats.begin("memcache.set", key=key)
        value = self.memcache.set(key, value, expires)
        stats.end()
        return value

    def add(self, key, value, expires=0):
        key = web.safestr(key)
        value = json.dumps(value)
        stats.begin("memcache.add", key=key)
        value = self.memcache.add(key, value, expires)
        stats.end()
        return value

    def delete(self, key):
        key = web.safestr(key)
        stats.begin("memcache.delete", key=key)
        value = self.memcache.delete(key)
        stats.end()
        return value


class ValkeyCache(Cache):
    """A sync cache on the ``async_cache_url`` backend: Valkey in Kubernetes, else a per-process "mem://".

    Each call waits on ``async_bridge``, whose loop alone uses this cache's client. Values are JSON, as in
    ``MemcacheCache``, so a hit returns a fresh copy with the same types. A failed command reads as a miss, and after
    a timeout or connection error the process skips Valkey for ``SKIP_SECS``, as python-memcached's ``dead_retry``
    does for a memcached server. Under "mem://", a delete reaches only the current process.
    """

    SKIP_SECS = 10
    # The causes, inside cashews' CacheBackendInteractionError, of a hung or unreachable Valkey.
    UNREACHABLE = (redis.exceptions.ConnectionError, redis.exceptions.TimeoutError, OSError)
    # cashews wraps a single command's errors; a pipeline's (set_many) come through unwrapped.
    ERRORS = (CacheBackendInteractionError, redis.exceptions.RedisError, OSError)

    def __init__(self):
        self.skip_until = 0.0

    @functools.cached_property
    def backend(self) -> cashews.Cache:
        return self._new_backend()

    @functools.cached_property
    def serving_backend(self) -> cashews.Cache:
        """The backend async code awaits on the loop serving requests: a Redis client's connections belong to one
        loop, and ``backend``'s to ``async_bridge``'s."""
        return self._new_backend()

    @staticmethod
    def _new_backend() -> cashews.Cache:
        backend = cashews.Cache()
        async_cache.setup(backend, settings.async_cache_url if (settings := _loaded_settings()) else "mem://", suppress=False)
        return backend

    def _run[R](self, command: Callable[[cashews.Cache], Coroutine[Any, Any, R]], miss: R) -> R:
        # async_bridge.run() can't wait on its own loop: code running there gets a miss and computes the value.
        if threading.current_thread() is async_bridge._thread:
            logger.warning("ValkeyCache called on the async_bridge thread; treating it as a miss")
            return miss
        if time.monotonic() < self.skip_until:
            return miss
        try:
            return async_bridge.run(command(self.backend))
        except self.ERRORS as e:
            return self._failed(e, miss)

    async def _run_async[R](self, command: Callable[[cashews.Cache], Coroutine[Any, Any, R]], miss: R) -> R:
        """``_run`` for async code on the loop serving requests (``async_cache.is_valkey_here()``)."""
        if time.monotonic() < self.skip_until:
            return miss
        try:
            return await command(self.serving_backend)
        except self.ERRORS as e:
            return self._failed(e, miss)

    def _failed[R](self, e: Exception, miss: R) -> R:
        cause = e.__cause__ if isinstance(e, CacheBackendInteractionError) else e
        if isinstance(cause, self.UNREACHABLE):
            self.skip_until = time.monotonic() + self.SKIP_SECS
            logger.warning(
                "Valkey is unreachable (%s: %s): skipping it for %ds; reads miss and writes and deletes are dropped",
                type(cause).__name__,
                cause,
                self.SKIP_SECS,
            )
        else:
            logger.warning("Valkey command failed; treating it as a miss", exc_info=True)
        return miss

    def get(self, key: str) -> Any:
        value = self._run(lambda c: c.get(key), None)
        return value and json.loads(value)

    def set(self, key: str, value: Any, expires=0) -> bool:
        return bool(self._run(lambda c: c.set(key, json.dumps(value), expire=expires or None), False))

    def add(self, key: str, value: Any, expires=0) -> bool:
        """Sets the key only if it's absent, atomically. False when Valkey is down."""
        return bool(self._run(lambda c: c.set(key, json.dumps(value), expire=expires or None, exist=False), False))

    def delete(self, key: str) -> bool:
        return bool(self._run(lambda c: c.delete(key), False))

    def delete_multi(self, keys: list[str]) -> None:
        if keys:  # DEL with no keys is an error in Valkey
            self._run(lambda c: c.delete_many(*keys), None)

    def get_multi(self, keys: list[str]) -> dict[str, Any]:
        values: tuple[Any, ...] = self._run(lambda c: c.get_many(*keys), ()) if keys else ()
        return {key: json.loads(value) for key, value in zip(keys, values) if value is not None}

    async def get_multi_async(self, keys: list[str]) -> dict[str, Any]:
        values: tuple[Any, ...] = await self._run_async(lambda c: c.get_many(*keys), ()) if keys else ()
        return {key: json.loads(value) for key, value in zip(keys, values) if value is not None}

    def set_multi(self, mapping: dict[str, Any], expires=0) -> None:
        if mapping:
            self._run(lambda c: c.set_many({key: json.dumps(value) for key, value in mapping.items()}, expire=expires or None), None)

    async def set_multi_async(self, mapping: dict[str, Any], expires=0) -> None:
        if mapping:
            await self._run_async(lambda c: c.set_many({key: json.dumps(value) for key, value in mapping.items()}, expire=expires or None), None)


memory_cache = MemoryCache()
memcache_cache = MemcacheCache()
valkey_cache = ValkeyCache()


def get_memcache():
    return memcache_cache


def _get_cache(engine):
    d = {
        "memory": memory_cache,
        "memcache": memcache_cache,
        "valkey": valkey_cache,
    }
    return d.get(engine)


def _loaded_settings() -> Settings | None:
    try:
        return get_settings()
    except RuntimeError:  # a script that never loaded the settings
        return None


def _memcache_to_valkey() -> bool:
    """Whether the ``memoize_to_valkey`` setting moves memcache entries to ``valkey_cache``.

    Only when ``async_cache_url`` is a Valkey server: under "mem://" each process would keep its own entries,
    so a delete, a lock or a single-use value would reach only the process that wrote it.
    """
    settings = _loaded_settings()
    return bool(settings and settings.memoize_to_valkey and async_cache.is_redis_url(settings.async_cache_url))


def shared_cache() -> Cache:
    """A cache every process shares: Valkey when ``memoize_to_valkey`` is on and ``async_cache_url`` is a Valkey
    server, else memcache. Values are JSON, so a hit returns the same types from either."""
    return valkey_cache if _memcache_to_valkey() else get_memcache()


async def in_shared_cache[R](call: Callable[[], R]) -> R:
    """Run ``call``, which uses ``shared_cache()``, from async code.

    With Valkey it runs on a worker thread: on ``async_bridge``'s own loop a Valkey command can't be waited on and
    reads as a miss, so a write would be lost. Memcache calls run inline.
    """
    if shared_cache() is valkey_cache:
        return await asyncio.to_thread(call)
    return call()


def _valkey_on_this_loop() -> bool:
    """Whether async code can await ``shared_cache()``'s Valkey directly, without a thread."""
    return shared_cache() is valkey_cache and async_cache.is_valkey_here()


async def shared_get_multi(keys: list[str]) -> dict[str, Any]:
    """``shared_cache().get_multi(keys)`` for async code. On the loop serving requests it awaits Valkey directly."""
    if _valkey_on_this_loop():
        return await valkey_cache.get_multi_async(keys)
    return await in_shared_cache(lambda: shared_cache().get_multi(keys))


async def shared_set_multi(mapping: dict[str, Any], expires: int) -> None:
    """``shared_cache().set_multi(mapping, expires)`` for async code. On the loop serving requests it awaits Valkey
    directly."""
    if _valkey_on_this_loop():
        await valkey_cache.set_multi_async(mapping, expires)
    else:
        await in_shared_cache(lambda: shared_cache().set_multi(mapping, expires=expires))


def memoize_cache(engine: Literal["memory", "memcache", "valkey"], *, tuple_key: bool = False) -> Cache:
    """The cache ``memoize(engine=engine)`` keeps a sync function's entries in.

    Delete a memoized entry through this, so the delete reaches the cache its reads use.

    :param tuple_key: whether the entry is a tuple key's first part, e.g. "d/works/OL1W"
    """
    if engine != "memcache" or not (settings := _loaded_settings()):
        return _get_cache(engine)
    to_valkey = settings.memoize_tuple_keys_to_valkey if tuple_key else settings.memoize_to_valkey
    return valkey_cache if to_valkey and async_cache.is_redis_url(settings.async_cache_url) else memcache_cache


class memoize:
    """Memoize decorator to cache results in various cache engines.

    Usage::

        @cache.memoize(engine="memcache")
        def some_func(args):
            pass

    Arguments::

    * engine:
        Engine to store the results. Available options are:
            * memory: stores the result in memory.
            * memcache: stores the result in memcached, or in Valkey when the
              ``memoize_to_valkey`` setting (string keys) or ``memoize_tuple_keys_to_valkey`` setting
              (tuple keys) is on with a Valkey ``async_cache_url``. An async function reaches Valkey on a worker thread.
            * valkey: stores the result in the ``async_cache_url`` setting's cache (see ``ValkeyCache``).
              Only for sync functions with string keys.

    * key:
        key to be used in the cache. If this is a string, arguments are append
        to it before making the cache-key. If this is a function, it's
        return-value is used as cache-key and this function is called with the
        arguments. If not specified, the default value is computed using the
        function name and module name.

    * expires:
        The amount of time in seconds the value should be cached. Pass expires=0 to cache indefinitely.
        (Not yet implemented)

    * background:
        Indicates that the value must be recomputed in the background after
        the timeout. Until the new value is ready, the function continue to
        return the same old value.
        (not yet implemented)

    * cacheable:
        Function to determine if the returned value is cacheable. Sometimes it
        is desirable to not cache return values generated due to error
        conditions. The cacheable function is called with (key, value) as
        arguments.

    Advanced Usage:

    Sometimes, it is desirable to store results of related functions in the
    same cache entry to reduce memory usage. It can be achieved by making the
    ``key`` function return a tuple of two values. (Not Implemented yet)

        @cache.memoize(engine="memcache", key=lambda page: (page.key, "history"))
        def get_history(page):
            pass

        @cache.memoize(engine="memory", key=lambda key: (key, "doc"))
        def get_page(key):
            pass
    """

    def __init__(
        self,
        engine: Literal["memory", "memcache", "valkey"],
        key: str | Callable[..., str | tuple],
        expires: int = 0,
        background: bool = False,
        cacheable: Callable | None = None,
    ):
        self.engine = engine
        self.cache = _get_cache(engine)
        self.keyfunc = key if callable(key) else functools.partial(build_memcache_key, key)
        self.cacheable = cacheable
        self.expires = expires

    def __call__(self, f):
        """Returns the memoized version of f."""

        if inspect.iscoroutinefunction(f):
            if self.engine == "valkey":
                # Waiting on async_bridge blocks the caller's event loop; async code should use async_cache directly.
                raise TypeError(f'memoize(engine="valkey") supports only sync functions; use async_cache for {f.__qualname__}')

            # Async function - return async wrapper
            @functools.wraps(f)
            async def async_func(*args, **kwargs):
                """The memoized async function.

                If this is the first call with these arguments, function :attr:`f` is called and the return value is cached.
                Otherwise, value from the cache is returned.
                """
                key = self.keyfunc(*args, **kwargs)
                value = await self._in_cache_thread(key, self.cache_get, key)
                if value is None:
                    value = await f(*args, **kwargs)
                    await self._in_cache_thread(key, self.cache_set, key, value)
                return value

            return async_func
        else:
            # Sync function - return sync wrapper (existing behavior)
            @functools.wraps(f)
            def func(*args, **kwargs):
                """The memoized function.

                If this is the first call with these arguments, function :attr:`f` is called and the return value is cached.
                Otherwise, value from the cache is returned.
                """
                key = self.keyfunc(*args, **kwargs)
                value = self.cache_get(key)
                if value is None:
                    value = f(*args, **kwargs)
                    self.cache_set(key, value)
                return value

            return func

    def cache_get(self, key: str | tuple):
        """Reads value of a key from the cache.

        When key is a string, this is equvivalant to::

            return cache[key]

        When key is a 2-tuple, this is equvivalant to::

            k0, k1 = key
            return cache[k0][k1]
        """
        if isinstance(key, tuple):
            k0, k1 = key
            d = self._cache_for(key).get(k0)
            return d and d.get(k1)
        else:
            return self._cache_for(key).get(key)

    def cache_set(self, key: str | tuple, value):
        """Sets a key to a given value in the cache.

        When key is a string, this is equvivalant to::

            cache[key] = value

        When key is a 2-tuple, this is equvivalant to::

            k0, k1 = key
            cache[k0][k1] = value
        """
        # When cacheable is provided, use it to determine whether or not the cache should be updated.
        if self.cacheable and self.cacheable(key, value) is False:
            return

        if isinstance(key, tuple):
            k1, k2 = key
            tuple_key_cache = self._cache_for(key)
            d = tuple_key_cache.get(k1) or {}
            d[k2] = value
            return tuple_key_cache.set(k1, d, expires=self.expires)
        else:
            return self._cache_for(key).set(key, value, expires=self.expires)

    async def _in_cache_thread(self, key: str | tuple, call: Callable[..., Any], *args):
        """Run ``call`` for an async function: on a worker thread when ``key``'s cache is Valkey, else inline.

        ``ValkeyCache`` waits on ``async_bridge``, which blocks a loop that isn't the bridge's and reads as a miss on it.
        """
        if self._cache_for(key) is valkey_cache:
            return await asyncio.to_thread(call, *args)
        return call(*args)

    def _cache_for(self, key: str | tuple) -> Cache:
        tuple_key = isinstance(key, tuple)
        if tuple_key and self.cache is valkey_cache:
            raise TypeError('memoize(engine="valkey") needs string keys: tuple keys follow the memoize_tuple_keys_to_valkey setting')
        return memoize_cache(self.engine, tuple_key=tuple_key)


def build_memcache_key(prefix: str, *args, **kw) -> str:
    key = prefix

    if args:
        key += "-" + json.dumps(args, separators=(",", ":"), sort_keys=True)[1:-1]
    if kw:
        key += "-" + json.dumps(kw, separators=(",", ":"), sort_keys=True)

    return key
