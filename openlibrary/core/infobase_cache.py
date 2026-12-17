"""Infobase document cache. Both Infobase and the connection middleware share the ib: namespace."""

import threading
import time
from typing import Any

from openlibrary.core import async_cache
from openlibrary.core.cache import _loaded_settings, valkey_cache
from openlibrary.utils.async_utils import async_bridge
from openlibrary.utils.olcompress import OLCompressor

# Bounds how stale a copy gets after a write from a process that can't reach Valkey.
EXPIRES = 60 * 60
KEY_PREFIX = "ib:"
# Nearly every page reads these several times, and they hardly ever change.
TYPE_PREFIX = "/type/"
TYPE_SECS = 60

_compressor = OLCompressor()


def to_valkey() -> bool:
    """Whether this process can read and invalidate the shared document cache."""
    settings = _loaded_settings()
    return bool(
        settings
        and settings.infobase_cache_to_valkey
        and async_cache.is_redis_url(settings.async_cache_url)
        and time.monotonic() >= valkey_cache.skip_until
        and threading.current_thread() is not async_bridge._thread
    )


async def get_multi_async(keys: list[str]) -> dict[str, str]:
    """``Client.get_multi`` for async code: the documents' JSON found in Valkey, or nothing unless the running loop
    can await Valkey directly (``async_cache.is_valkey_here()``)."""
    if not (keys and to_valkey() and async_cache.is_valkey_here()):
        return {}
    values: tuple[Any, ...] = await valkey_cache._run_async(lambda c: c.get_many(*(KEY_PREFIX + k for k in keys)), ())
    return {k: _compressor.decompress(v) for k, v in zip(keys, values) if isinstance(v, bytes)}


def _key(key: str | bytes) -> str:
    return key.decode() if isinstance(key, bytes) else key


class Client:
    """Store compressed Infobase documents in Valkey."""

    def __init__(self):
        self.types: dict[str, tuple[float, str]] = {}

    def __getitem__(self, key):
        if (value := self.get(key)) is None:
            raise KeyError(key)
        return value

    def __setitem__(self, key, value):
        self.set(key, value)

    def update(self, mapping):
        self.set_multi(mapping)

    def clear(self):
        self.types.clear()
        if to_valkey():
            valkey_cache._run(lambda c: c.delete_match(KEY_PREFIX + "*"), None)

    def get(self, key):
        if not to_valkey():
            return None
        if (entry := self.types.get(_key(key))) and entry[0] > time.monotonic():
            return entry[1]
        value = self.get_multi([key]).get(_key(key))
        if value is not None and _key(key).startswith(TYPE_PREFIX):
            self.types[_key(key)] = (time.monotonic() + TYPE_SECS, value)
        return value

    def get_multi(self, keys):
        if not keys or not to_valkey():
            return {}
        keys = [_key(k) for k in keys]
        values = valkey_cache._run(lambda c: c.get_many(*(KEY_PREFIX + k for k in keys)), ())
        return {k: _compressor.decompress(v) for k, v in zip(keys, values) if isinstance(v, bytes)}

    def set(self, key, val, time=0):
        return self.set_multi({key: val}, time)

    def set_multi(self, mapping, time=0):
        for key in mapping:
            self.types.pop(_key(key), None)
        if mapping and to_valkey():
            values = {KEY_PREFIX + _key(k): _compressor.compress(v) for k, v in mapping.items()}
            valkey_cache._run(lambda c: c.set_many(values, expire=time or EXPIRES), None)

    def delete(self, key):
        self.delete_multi([key])

    def delete_multi(self, keys):
        keys = [_key(key) for key in keys]
        for key in keys:
            self.types.pop(key, None)
        if keys and to_valkey():
            valkey_cache._run(lambda c: c.delete_many(*(KEY_PREFIX + key for key in keys)), None)
