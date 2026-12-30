"""Search utilities."""

import hashlib
import logging
import os
import zlib
from typing import Any
from urllib.parse import urlencode

import httpx2

from infogami import config
from openlibrary.core import async_cache
from openlibrary.utils.async_utils import async_bridge
from openlibrary.utils.solr import DEFAULT_PASS_TIME_ALLOWED, DEFAULT_SOLR_TIMEOUT_SECONDS, Solr

logger = logging.getLogger("openlibrary.worksearch")

_ACTIVE_SOLR: Solr | None = None


def get_solr():
    global _ACTIVE_SOLR
    if not _ACTIVE_SOLR:
        if os.environ.get("OL_SOLR_BASE_URL"):
            base_url = os.environ["OL_SOLR_BASE_URL"]
        else:
            base_url = config.plugin_worksearch.get("solr_base_url")

        _ACTIVE_SOLR = Solr(base_url)
    return _ACTIVE_SOLR


async def execute_solr_query_async(
    solr_path: str,
    params: dict | list[tuple[str, Any]],
    _timeout: int | None = DEFAULT_SOLR_TIMEOUT_SECONDS,
    _pass_time_allowed: bool = DEFAULT_PASS_TIME_ALLOWED,
) -> httpx2.Response | None:
    try:
        response = await get_solr().raw_request(
            solr_path,
            urlencode(params),
            _timeout=_timeout,
            _pass_time_allowed=_pass_time_allowed,
        )
    except httpx2.HTTPError:
        logger.exception("Failed solr query")
        return None
    # HAProxy answers with its own HTML page when it can't reach Solr. Solr's own errors are JSON.
    if response.is_server_error and "json" not in response.headers.get("Content-Type", ""):
        logger.warning("Solr's proxy answered %s", response.status_code)
        return None
    return response


execute_solr_query = async_bridge.wrap(execute_solr_query_async)

SUGGESTION_CACHE_SECONDS = 10 * 60
# Anyone can make up searches, so these bound what suggestions take from the cache everything else shares:
# at most 4096 * 24 KB = 96 MB. Ten results are usually 2-7 KB compressed, and about 18 KB for "shakespeare".
SUGGESTION_CACHE_SLOTS = 4096
SUGGESTION_CACHE_MAX_BYTES = 24 * 1024


def suggestion_cache_keys(query_hash: str) -> list[str]:
    """The two slots a search may be stored in. With only one, popular searches that share it would keep evicting each other."""
    return [f"solr-suggestion:{int(half, 16) % SUGGESTION_CACHE_SLOTS}" for half in (query_hash[:32], query_hash[32:])]


async def execute_suggestion_query_async(solr_path: str, params: list[tuple[str, Any]]) -> httpx2.Response | None:
    """``execute_solr_query_async`` for searches made as people type: many type the same first letters,
    so answers are shared for a few minutes. An answer is stored with a hash of the whole Solr query, which
    already includes everything that differs between patrons (language, print-disabled access).
    """
    query_hash = hashlib.sha256(f"{solr_path}?{urlencode(params)}".encode()).hexdigest()
    keys = suggestion_cache_keys(query_hash)
    slots = await async_cache.cache.get_many(*keys)
    for slot in slots:
        # Another search may be using the slot.
        if slot and slot[0] == query_hash:
            return httpx2.Response(200, content=zlib.decompress(slot[1]))
    response = await execute_solr_query_async(solr_path, params)
    if response is not None and response.is_success:
        result = response.json()
        # An empty answer is cheap to ask for again, and caching it would hide a book someone just added.
        if result.get("response", {}).get("numFound") and not result.get("responseHeader", {}).get("partialResults"):
            compressed = zlib.compress(response.content, level=1)
            if len(compressed) <= SUGGESTION_CACHE_MAX_BYTES:
                key = next((key for key, slot in zip(keys, slots) if not slot), keys[0])
                await async_cache.cache.set(key, (query_hash, compressed), expire=SUGGESTION_CACHE_SECONDS)
    return response
