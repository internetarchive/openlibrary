"""Caching utilities."""

import asyncio
import functools
import hashlib
import inspect
import json
import logging
import random
import string
import threading
import time
from collections.abc import Callable, Coroutine
from typing import Any, Literal, ParamSpec, TypeVar, cast

import cashews
import redis.exceptions
import web
from cashews.exceptions import CacheBackendInteractionError

from infogami.infobase.client import Nothing
from openlibrary.core import async_cache
from openlibrary.core.helpers import NothingEncoder
from openlibrary.settings import Settings, get_settings
from openlibrary.utils.async_utils import async_bridge
from openlibrary.utils.dateutil import MINUTE_SECS

__all__ = [
    "Cache",
    "MemoryCache",
    "ValkeyCache",
    "background_memoize",
    "in_shared_cache",
    "memoize",
    "memoize_cache",
    "shared_cache",
    "shared_get",
    "shared_get_multi",
    "shared_set",
    "shared_set_multi",
]

DEFAULT_CACHE_LIFETIME = 2 * MINUTE_SECS
# A refresh that takes longer than this may run twice at once.
REFRESH_FLAG_SECS = 5 * MINUTE_SECS

logger = logging.getLogger("openlibrary.cache")

P = ParamSpec("P")
T = TypeVar("T")


class background_memoize[**P, T]:
    """Cache JSON-encodable results in Valkey and refresh stale results in the background."""

    def __init__(
        self,
        f: Callable[P, T],
        key_prefix: str | None = None,
        timeout: int = MINUTE_SECS,
        prethread: Callable[[], None] | None = None,
        hash_args: bool = False,
    ):
        """Creates a new memoized function for ``f``."""
        self.f: Callable[P, T] = f
        self.key_prefix = key_prefix or self._generate_key_prefix()
        self.timeout = timeout

        self.stats = web.storage(calls=0, hits=0, updates=0, async_updates=0)
        self.active_threads: dict[str, threading.Thread] = {}
        self.prethread = prethread
        self.hash_args = hash_args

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
        to Valkey when not available. Updates asynchronously after timeout.
        """

        self.stats.calls += 1

        value_time = self.cache_get(args, kw)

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

    def update_async(self, *args: P.args, **kw: P.kwargs) -> None:
        """Starts the update process asynchronously."""
        t = threading.Thread(target=self._update_async_worker, args=args, kwargs=kw)
        self.active_threads[t.name] = t
        t.start()

    def _update_async_worker(self, *args: P.args, **kw: P.kwargs) -> None:
        key = self.compute_key(args, kw) + "/flag"
        flags = shared_cache()
        if not flags.add(key, "true", REFRESH_FLAG_SECS):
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
        """Computes and caches the value.

        Returns the computed value.
        """
        value = self.f(*args, **kw)
        t = time.time()

        self.cache_set(args, kw, value, t)
        return value, t

    def join_threads(self) -> None:
        """Waits for all active threads to finish.

        Used only in testing.
        """
        for name, thread in list(self.active_threads.items()):
            thread.join()

    def encode_args(self, args: tuple, kw: dict | None = None) -> str:
        """Encodes arguments to construct the cache key."""
        kw = kw or {}

        # strip [ and ] from key
        a = self.json_encode(list(args))[1:-1]

        if kw:
            a = a + "-" + self.json_encode(kw)
        if self.hash_args:
            return f"{hashlib.md5(a.encode('utf-8')).hexdigest()}"
        return a

    def compute_key(self, args: tuple, kw: dict) -> str:
        """Computes cache key for storing result of function call with given arguments."""
        key = self.key_prefix + "$" + self.encode_args(args, kw)
        return key.replace(" ", "_")  # Preserve keys already in Valkey.

    def json_encode(self, value: Any) -> str:
        """json.dumps without extra spaces.

        Keep the serialization used by existing Valkey entries.
        """
        return json.dumps(
            [] if isinstance(value, Nothing) else value,
            separators=(",", ":"),
            cls=NothingEncoder,
        )

    def cache_set(self, args: tuple, kw: dict, value: T, time: float) -> None:
        """Adds the value and its computation time to the cache. Key is computed from the arguments."""
        key = self.compute_key(args, kw)
        json_data = self.json_encode([value, time])

        shared_cache().set(key, json_data)

    def cache_delete(self, args: tuple, kw: dict) -> None:
        key = self.compute_key(args, kw)
        shared_cache().delete(key)

    def cache_delete_by_args(self, *args, **kw):
        """A helper method to let you pass in arguments normally instead of as a tuple and dict"""
        self.cache_delete(args, kw)

    def cache_get(self, args: tuple, kw: dict) -> tuple[T, float] | None:
        """Reads the value from the cache. Key is computed from the arguments.

        Returns (value, time) when the value is available, None otherwise.
        """
        key = self.compute_key(args, kw)

        if json_str := cast(str, shared_cache().get(key)):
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

    def delete_multi(self, keys: list[str]) -> None:
        for key in keys:
            self.delete(key)

    def get_multi(self, keys: list[str]) -> dict[str, Any]:
        """Returns the values of the keys that are present, by key."""
        raise NotImplementedError

    def set_multi(self, mapping: dict[str, Any], expires=0):
        raise NotImplementedError


class MemoryCache(Cache):
    """Cache implementation in memory.

    Note: expires is ignored. Values stay until deleted or cleared.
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


class DisabledCache(Cache):
    """A shared cache without a configured backend."""

    def get(self, key):
        return None

    def set(self, key, value, expires=0):
        return False

    def add(self, key, value, expires=0):
        return False

    def delete(self, key):
        return False

    def get_multi(self, keys):
        return {}

    def set_multi(self, mapping, expires=0):
        pass

    def delete_multi(self, keys):
        pass


class ValkeyCache(Cache):
    """A sync cache on the configured Valkey backend, with JSON values.

    Each call waits on the async bridge. After a timeout or connection error,
    reads miss and writes are skipped for a short period.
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
        """Await a command on the request loop or on the async bridge's own loop."""
        if time.monotonic() < self.skip_until:
            return miss
        backend = self.backend if threading.current_thread() is async_bridge._thread else self.serving_backend
        try:
            return await command(backend)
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

    async def get_async(self, key: str) -> Any:
        value = await self._run_async(lambda c: c.get(key), None)
        return value and json.loads(value)

    def set(self, key: str, value: Any, expires=0) -> bool:
        return bool(self._run(lambda c: c.set(key, json.dumps(value), expire=expires or None), False))

    async def set_async(self, key: str, value: Any, expires: int) -> None:
        await self._run_async(lambda c: c.set(key, json.dumps(value), expire=expires or None), False)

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
disabled_cache = DisabledCache()
valkey_cache = ValkeyCache()


def _loaded_settings() -> Settings | None:
    try:
        return get_settings()
    except RuntimeError:  # a script that never loaded the settings
        return None


def shared_cache() -> Cache:
    """Return Valkey for a shared URL, or a disabled cache when one is unavailable."""
    settings = _loaded_settings()
    if settings and async_cache.is_redis_url(settings.async_cache_url):
        return valkey_cache
    return disabled_cache


async def in_shared_cache[R](call: Callable[[], R]) -> R:
    """Run ``call``, which uses ``shared_cache()``, from async code.

    With Valkey it runs on a worker thread: on ``async_bridge``'s own loop a Valkey command can't be waited on and
    reads as a miss, so a write would be lost.
    """
    if shared_cache() is valkey_cache:
        return await asyncio.to_thread(call)
    return call()


def _valkey_on_this_loop() -> bool:
    """Whether async code can await ``shared_cache()``'s Valkey directly, without a thread."""
    return shared_cache() is valkey_cache and async_cache.is_valkey_here()


def _can_await_single_key() -> bool:
    return shared_cache() is valkey_cache and (threading.current_thread() is async_bridge._thread or async_cache.is_valkey_here())


async def shared_get(key: str) -> Any:
    """Read the shared cache, directly awaiting Valkey when this loop owns its client."""
    if _can_await_single_key():
        return await valkey_cache.get_async(key)
    return await in_shared_cache(lambda: shared_cache().get(key))


async def shared_set(key: str, value: Any, expires: int) -> None:
    """Write the shared cache, directly awaiting Valkey when this loop owns its client."""
    if _can_await_single_key():
        await valkey_cache.set_async(key, value, expires)
    else:
        await in_shared_cache(lambda: shared_cache().set(key, value, expires=expires))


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


def memoize_cache(engine: Literal["memory", "valkey"]) -> Cache:
    """Return the cache used by memoized reads and writes."""
    return memory_cache if engine == "memory" else shared_cache()


class memoize:
    """Cache a sync or async function's results in Valkey or process memory.

    Two-part keys keep related results together under the first part, where
    expiration and invalidation apply to the entire entry.
    """

    def __init__(
        self,
        engine: Literal["memory", "valkey"],
        key: str | Callable[..., str | tuple],
        expires: int = 0,
        background: bool = False,
        cacheable: Callable | None = None,
    ):
        self.engine = engine
        self.keyfunc = key if callable(key) else functools.partial(build_cache_key, key)
        self.cacheable = cacheable
        self.expires = expires

    def __call__(self, f):
        """Returns the memoized version of f."""

        if inspect.iscoroutinefunction(f):
            # Async function - return async wrapper
            @functools.wraps(f)
            async def async_func(*args, **kwargs):
                """The memoized async function.

                If this is the first call with these arguments, function :attr:`f` is called and the return value is cached.
                Otherwise, value from the cache is returned.
                """
                key = self.keyfunc(*args, **kwargs)
                value = await self._in_cache_thread(self.cache_get, key)
                if value is None:
                    value = await f(*args, **kwargs)
                    await self._in_cache_thread(self.cache_set, key, value)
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
            d = memoize_cache(self.engine).get(k0)
            return d and d.get(k1)
        else:
            return memoize_cache(self.engine).get(key)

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
            tuple_key_cache = memoize_cache(self.engine)
            d = tuple_key_cache.get(k1) or {}
            d[k2] = value
            return tuple_key_cache.set(k1, d, expires=self.expires)
        else:
            return memoize_cache(self.engine).set(key, value, expires=self.expires)

    async def _in_cache_thread(self, call: Callable[..., Any], *args):
        """Run ``call`` for an async function: on a worker thread when the memoized cache is Valkey, else inline.

        ``ValkeyCache`` waits on ``async_bridge``, which blocks a loop that isn't the bridge's and reads as a miss on it.
        """
        if memoize_cache(self.engine) is valkey_cache:
            return await asyncio.to_thread(call, *args)
        return call(*args)


def build_cache_key(prefix: str, *args, **kw) -> str:
    key = prefix

    if args:
        key += "-" + json.dumps(args, separators=(",", ":"), sort_keys=True)[1:-1]
    if kw:
        key += "-" + json.dumps(kw, separators=(",", ":"), sort_keys=True)

    return key
