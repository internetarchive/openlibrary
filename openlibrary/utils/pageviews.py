"""Page view counts in Valkey, for a scheduled job to drain into the page view store.

A page view is a GET of an HTML page that answered 200, other than a prefetch, a script's fetch, the bot check page or a file
under ``/static/``. Each adds one to a field of the hash for its 5-minute window, ``pv:5m:YYYYMMDDHHMM`` (UTC). The field is
``page_type|page_key|work_key|edition_key|agent|logged_in|referer``:

* ``page_type``: ``work``, ``edition``, ``author``, ``list``, ``subject``, ``home``, ``search`` or ``other``.
* ``page_key``: percent-encoded, e.g. ``OL1W`` or ``place:paris``; the kind of search for ``search`` (never the
  query); the route template for ``other``.
* ``work_key``, ``edition_key``: the page's own key; on a work page, the edition ``?edition=`` names, and on an edition
  page, its work, which the page sends in the ``X-OL-Work`` header.
* The three keys are empty for spiders, which visit so many pages that keys would fill the windows.
* ``agent``: ``u`` (user), ``a`` (automated: crawler trap or HTTP/1) or ``s`` (spider), as Wikimedia's ``agent_type``.
* ``logged_in``: ``1`` or ``0``.
* ``referer``: ``n`` (none), ``i`` (internal), ``s`` (search engine), ``e`` (external) or ``x`` (unreadable).

A visitor (IP and user agent) viewing the same page again in the same window isn't counted again. Each window
has a set of hashes of the visitors and pages it has counted, kept for ``SEEN_TTL_SECS`` and salted with a random
salt that changes every UTC day. The counts themselves never say who viewed a page.

Each process counts in memory and sends the counts every ``FLUSH_SECS``; counts that fail to send are dropped.
"""

from __future__ import annotations

import atexit
import hmac
import logging
import os
import re
import threading
import time
from collections import Counter
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, quote, urlsplit

import redis
from prometheus_client import Counter as PrometheusCounter

from openlibrary.core import async_cache
from openlibrary.settings import get_settings
from openlibrary.utils.request_context import _compute_is_recognized_bot

if TYPE_CHECKING:
    from collections.abc import Mapping

    from starlette.requests import Request

logger = logging.getLogger("openlibrary.pageviews")

KEY_PREFIX = "pv:5m:"
WINDOW_MINUTES = 5
# Long enough for the drain job to catch up after an outage
TTL_SECS = 2 * 24 * 3600
FLUSH_SECS = 10
SEEN_PREFIX = "pv:seen:"
# A window's set must outlast the window and the last flush of its views
SEEN_TTL_SECS = 15 * 60
SALT_PREFIX = "pv:salt:"

DROPPED = PrometheusCounter("ol_page_views_dropped_total", "Page views counted in a process but not sent to Valkey.")

# Route templates (as http_requests_total's handler label names them) of the pages counted as a record's view
_PAGE_TYPES = {
    "/works/OL{work_id}W/{title}": "work",
    "/books/OL{edition_id}M/{title}": "edition",
    "/authors/OL{author_id}A/{title}": "author",
    "/lists/{list_id}/{title}": "list",
    "/people/{username}/lists/{list_id}/{title}": "list",
    "/series/{list_id}/{title}": "list",
    "/subjects/{key}": "subject",
}
WORK_HEADER = "X-OL-Work"
_WORK_KEY = re.compile(r"OL\d{1,12}W")
_EDITION_PARAM = re.compile(r"(?:key:)?/books/(OL\d{1,12}M)")
_SEARCH_ENGINES = re.compile(
    r"(?:^|\.)(?:google\.[a-z.]+|bing\.com|duckduckgo\.com|search\.yahoo\.com|yandex\.[a-z.]+|baidu\.com|ecosia\.org"
    r"|qwant\.com|search\.brave\.com|startpage\.com|naver\.com|seznam\.cz|yahoo\.co\.jp)$"
)
_FRAMES = {"iframe", "frame", "embed", "object"}
_SAFE = ":/{}?="
# Subject keys come from the URL, so they are capped to keep made-up URLs from growing Valkey much
_MAX_KEY = 100


def is_page_view(method: str, status: str, content_type: str, path: str, headers: Mapping[str, str]) -> bool:
    if method != "GET" or status != "200" or not content_type.lower().startswith("text/html") or path.startswith("/static/") or path == "/verify_human":
        return False
    # Pages fetched by the service worker arrive with Sec-Fetch-Dest "empty", so go by the mode
    if headers.get("sec-fetch-mode", "navigate") != "navigate" or headers.get("sec-fetch-dest") in _FRAMES:
        return False
    purpose = f"{headers.get('sec-purpose', '')} {headers.get('purpose', '')}".lower()
    return "prefetch" not in purpose


def page(path: str, query: str, handler: str) -> tuple[str, str, str, str]:
    """``(page_type, page_key, work_key, edition_key)``. ``handler`` is the request's route template."""
    if handler == "/":
        return "home", "", "", ""
    if handler == "/search" or handler.startswith("/search/"):
        return "search", handler.removeprefix("/search").strip("/"), "", ""
    params = parse_qs(query)
    # ?v=N shows an old revision of a record under the record's own template
    if (page_type := _PAGE_TYPES.get(handler)) is None or "v" in params:
        return "other", quote(handler, safe=_SAFE), "", ""
    if page_type == "subject":
        return "subject", quote(path.removeprefix("/subjects/")[:_MAX_KEY], safe=_SAFE), "", ""
    key = path.split("/")[-2]  # every record template ends in /<key>/{title}
    if page_type == "work":
        edition = params.get("edition", [""])[0]
        return "work", key, key, (m.group(1) if (m := _EDITION_PARAM.fullmatch(edition)) else "")
    if page_type == "edition":
        return "edition", key, "", key
    return page_type, key, "", ""


def agent(user_agent: str | None, hhcl: str | None, protocol: str | None) -> str:
    """``protocol`` is the client's HTTP version from nginx, e.g. ``HTTP/2.0``."""
    if not user_agent or _compute_is_recognized_bot(user_agent):
        return "s"
    if hhcl == "1" or (protocol and protocol.startswith("HTTP/1")):
        return "a"
    return "u"


def referer(value: str | None, host: str) -> str:
    if not value:
        return "n"
    try:
        referer_host = (urlsplit(value).hostname or "").lower()
    except ValueError:
        referer_host = ""
    if not referer_host:
        return "x"
    if referer_host in (host, "localhost", "openlibrary.org") or referer_host.endswith(".openlibrary.org"):
        return "i"
    return "s" if _SEARCH_ENGINES.search(referer_host) else "e"


def window_key(now: datetime) -> str:
    """``now`` in UTC."""
    return KEY_PREFIX + now.replace(minute=now.minute - now.minute % WINDOW_MINUTES).strftime("%Y%m%d%H%M")


class _Buffer:
    """Counts not yet sent to Valkey."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        # Keyed by (window key, field, visitor); visitor is None for views counted without deduplication
        self.counts: Counter[tuple[str, str, str | None]] = Counter()
        self.pid: int | None = None
        self.client: redis.Redis | None = None
        self.salt = ("", b"")  # (day, salt)

    def add(self, key: str, field: str, url: str, visitor: str | None) -> None:
        with self.lock:
            if self.pid != os.getpid():  # a forked worker has no flush thread
                self._start(url)
            self.counts[key, field, visitor] += 1

    def _start(self, url: str) -> None:
        self.pid = os.getpid()
        self.counts.clear()
        self.client = redis.Redis.from_url(url, socket_timeout=1, socket_connect_timeout=0.5)
        threading.Thread(target=self._run, name="pageviews-flush", daemon=True).start()
        atexit.register(self.flush)

    def _run(self) -> None:
        while True:
            time.sleep(FLUSH_SECS)
            self.flush()

    def flush(self) -> None:
        with self.lock:
            counts, self.counts = self.counts, Counter()
            client = self.client
        if not counts or client is None:
            return
        try:
            self._send(client, counts)
        except (redis.RedisError, OSError) as e:
            dropped = sum(counts.values())
            DROPPED.inc(dropped)
            logger.warning("Couldn't send %d page views to Valkey (%s: %s); dropped them", dropped, type(e).__name__, e)

    def _send(self, client: redis.Redis, counts: Counter[tuple[str, str, str | None]]) -> None:
        totals: Counter[tuple[str, str]] = Counter()
        unique = []
        for (key, field, visitor), n in counts.items():
            if visitor is None:
                totals[key, field] += n
            else:
                unique.append((key, field, visitor))
        if unique:
            salt = self._salt(client)
            pipe = client.pipeline(transaction=False)
            for key, _, visitor in unique:
                pipe.sadd(SEEN_PREFIX + key.removeprefix(KEY_PREFIX), hmac.new(salt, visitor.encode(), "sha256").hexdigest()[:16])
            for key in {key for key, _, _ in unique}:
                pipe.expire(SEEN_PREFIX + key.removeprefix(KEY_PREFIX), SEEN_TTL_SECS)
            for (key, field, _), added in zip(unique, pipe.execute(), strict=False):
                totals[key, field] += added
        pipe = client.pipeline(transaction=False)
        for (key, field), n in totals.items():
            if n:
                pipe.hincrby(key, field, n)
        for key in {key for key, _ in totals}:
            pipe.expire(key, TTL_SECS, nx=True)
        pipe.execute()

    def _salt(self, client: redis.Redis) -> bytes:
        """Today's salt, shared by every process through Valkey."""
        if self.salt[0] != (today := datetime.now(UTC).strftime("%Y%m%d")):
            salt = os.urandom(16)
            self.salt = (today, client.set(SALT_PREFIX + today, salt, nx=True, get=True, ex=2 * 24 * 3600) or salt)
        return self.salt[1]


_buffer = _Buffer()


def count(request: Request, status: str, content_type: str, handler: str, logged_in: bool, work_header: str = "") -> None:
    """``work_header`` is the response's ``X-OL-Work`` header: an edition page's work, e.g. ``OL1W``."""
    path, headers = request.scope["path"], request.headers
    if not is_page_view(request.method, status, content_type, path, headers):
        return
    if not async_cache.is_redis_url(url := get_settings().async_cache_url):
        return
    page_type, *keys = page(path, request.scope.get("query_string", b"").decode("latin-1"), handler)
    if page_type == "edition" and _WORK_KEY.fullmatch(work_header):
        keys[1] = work_header
    agent_type = agent(headers.get("user-agent"), headers.get("x-hhcl"), headers.get("x-ol-protocol"))
    visitor = None
    if agent_type == "s":
        keys = ["", "", ""]
    else:
        # nginx sets X-Forwarded-For to the client's address
        ip = headers.get("x-forwarded-for", "").split(",")[0].strip() or (request.client.host if request.client else "")
        visitor = "|".join((ip, headers.get("user-agent", ""), page_type, *keys))
    field = (
        page_type,
        *keys,
        agent_type,
        "1" if logged_in else "0",
        referer(headers.get("referer"), headers.get("host", "").split(":")[0].lower()),
    )
    _buffer.add(window_key(datetime.now(UTC)), "|".join(field), url, visitor)
