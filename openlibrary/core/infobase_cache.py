"""Infobase's document cache in Valkey, behind the ``infobase_cache_to_valkey`` setting.

Both layers that cache documents by key, e.g. "/works/OL1W", use a ``Client``: ``MemcacheMiddleware``
(openlibrary/plugins/openlibrary/connection.py) and Infobase's global cache (``MemcachedDict`` in
openlibrary/plugins/ol_infobase.py).
"""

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
    """Whether documents are read from Valkey: the setting is on, ``async_cache_url`` is a Valkey server, and
    ``valkey_cache`` isn't skipping it. Memcached, which every write still updates, serves otherwise.

    Code on ``async_bridge``'s thread also uses memcached: ``valkey_cache`` can't wait on that thread's own loop.
    """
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
    """An ``olmemcache.Client`` that reads documents from Valkey while ``to_valkey()``, compressed as in memcached.

    Every write and delete still goes to memcached: the Solr updater on ol-home0, which can't reach Valkey, reads
    documents there, and it serves again when the setting goes off.
    """

    def __init__(self, memcache):
        self.memcache = memcache
        self.types: dict[str, tuple[float, str]] = {}

    def __getattr__(self, name: str) -> Any:
        return getattr(self.memcache, name)

    def get(self, key):
        if not to_valkey():
            return self.memcache.get(key)
        if (entry := self.types.get(_key(key))) and entry[0] > time.monotonic():
            return entry[1]
        value = self.get_multi([key]).get(_key(key))
        if value is not None and _key(key).startswith(TYPE_PREFIX):
            self.types[_key(key)] = (time.monotonic() + TYPE_SECS, value)
        return value

    def get_multi(self, keys):
        if not to_valkey():
            return self.memcache.get_multi(keys)
        keys = [_key(k) for k in keys]
        values = valkey_cache._run(lambda c: c.get_many(*(KEY_PREFIX + k for k in keys)), ())
        return {k: _compressor.decompress(v) for k, v in zip(keys, values) if isinstance(v, bytes)}

    def set(self, key, val, time=0):
        return self.set_multi({key: val}, time)

    def set_multi(self, mapping, time=0):
        self._set_valkey(mapping, time)
        return self.memcache.set_multi(mapping, time)

    def add(self, key, val, time=0):
        # Only for a document at a given revision, which never changes, so Valkey can just set it.
        self._set_valkey({key: val}, time)
        return self.memcache.add(key, val, time)

    def delete(self, key, *args, **kwargs):
        self._delete_valkey([key])
        return self.memcache.delete(key, *args, **kwargs)

    def delete_multi(self, keys, *args, **kwargs):
        self._delete_valkey(keys)
        return self.memcache.delete_multi(keys, *args, **kwargs)

    def _delete_valkey(self, keys):
        if keys and to_valkey():
            keys = [_key(k) for k in keys]
            for k in keys:
                self.types.pop(k, None)
            valkey_cache._run(lambda c: c.delete_many(*(KEY_PREFIX + k for k in keys)), None)

    def _set_valkey(self, mapping, time):
        if to_valkey():
            for k in mapping:
                self.types.pop(_key(k), None)
            values = {KEY_PREFIX + _key(k): _compressor.compress(v) for k, v in mapping.items()}
            valkey_cache._run(lambda c: c.set_many(values, expire=time or EXPIRES), None)
