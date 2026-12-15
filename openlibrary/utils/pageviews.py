"""Page view counts in Valkey, which a scheduled job drains into the page view store.

A page view is a GET of an HTML page that answered 200, other than a prefetch, a fetch from a page's script or a
file under ``/static/``. Each adds one to a field of the
hash for its 5-minute window, ``pv:5m:YYYYMMDDHHMM`` (the window's start, in UTC). A field is
``page_type|page_key|work_key|edition_key|agent|logged_in|js|referer``:

* ``page_type``: ``work``, ``edition``, ``author``, ``list``, ``subject``, ``home``, ``search`` or ``other``.
* ``page_key``: the page's id, e.g. ``OL1W``, ``OL1L`` or ``place:paris``; for ``search`` the kind of search
  (``authors``, ``inside``) but never the query; for ``other`` the route's path template, e.g. ``/trending/{key}``.
* ``work_key``, ``edition_key``: a work page's own key and the edition its ``?edition=`` names, if it names one by
  key; an edition page's own key. An edition page's work is left to the job.
* ``agent``: ``u`` (user), ``a`` (automated: the crawler-trap flag, or HTTP/1) or ``s`` (spider: a known crawler's
  user agent, or none). Wikimedia's ``agent_type``.
* ``logged_in``, ``js``: ``1`` or ``0``. ``js`` is the ``ol_js`` cookie, which the site's JavaScript sets.
* ``referer``: ``n`` (none), ``i`` (internal), ``s`` (a search engine), ``e`` (other external) or ``x`` (unreadable).

Keys are percent-encoded, so a field always has 8 parts.

Requests only add to a counter in their own process; a thread in each process sends the counts to Valkey every
``FLUSH_SECS``. A process that is killed loses its last few seconds of counts, and counts that fail to send are
dropped (``ol_page_views_dropped_total``).
"""

from __future__ import annotations

import atexit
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

logger = logging.getLogger("openlibrary.pageviews")

KEY_PREFIX = "pv:5m:"
WINDOW_MINUTES = 5
# Long enough for the job to drain a window after an outage of a day or so; Valkey isn't the store.
TTL_SECS = 2 * 24 * 3600
FLUSH_SECS = 10

DROPPED = PrometheusCounter("ol_page_views_dropped_total", "Page views counted in a process but not sent to Valkey.")

_PAGES = (
    ("work", re.compile(r"/works/(OL\d+W)(?:/[^/]*)?")),
    ("edition", re.compile(r"/books/(OL\d+M)(?:/[^/]*)?")),
    ("author", re.compile(r"/authors/(OL\d+A)(?:/[^/]*)?")),
    ("list", re.compile(r"(?:/people/[^/]+)?/lists/(OL\d+L)(?:/[^/]*)?")),
    ("subject", re.compile(r"/subjects/([^/]+)")),
)
# A readable URL's last part is the title, except for these, which are other pages of the same record.
_NOT_TITLES = {"edit", "borrow", "daisy", "lists", "editions", "widget", "history", "observations", "notes"}
_EDITION_PARAM = re.compile(r"(?:key:)?/books/(OL\d+M)")
_SEARCH_ENGINES = re.compile(
    r"(?:^|\.)(?:google\.[a-z.]+|bing\.com|duckduckgo\.com|search\.yahoo\.com|yandex\.[a-z.]+|baidu\.com|ecosia\.org"
    r"|qwant\.com|search\.brave\.com|startpage\.com|naver\.com|seznam\.cz|yahoo\.co\.jp)$"
)
_FRAMES = {"iframe", "frame", "embed", "object"}
# Only page keys are encoded: OLIDs never need it, subject and route keys might.
_SAFE = ":/{}"


def is_page_view(method: str, status: str, content_type: str, path: str, headers: Mapping[str, str]) -> bool:
    if method != "GET" or status != "200" or not content_type.lower().startswith("text/html") or path.startswith("/static/"):
        return False
    # Browsers mark a page someone opens "navigate" (a script's fetch is "cors" or the like), even when the service
    # worker fetches it; its destination is then "empty" rather than "document", so only frames are told apart by it.
    if headers.get("sec-fetch-mode", "navigate") != "navigate" or headers.get("sec-fetch-dest") in _FRAMES:
        return False
    purpose = f"{headers.get('sec-purpose', '')} {headers.get('purpose', '')}".lower()
    return "prefetch" not in purpose


def page(path: str, query: str, handler: str) -> tuple[str, str, str, str]:
    """``(page_type, page_key, work_key, edition_key)`` for a page at ``path`` served by the route ``handler``."""
    if path == "/":
        return "home", "", "", ""
    if path == "/search" or path.startswith("/search/"):
        return "search", path.removeprefix("/search").strip("/"), "", ""
    for page_type, pattern in _PAGES:
        if (match := pattern.fullmatch(path)) and path.rsplit("/", 1)[-1] not in _NOT_TITLES:
            key = match.group(1)
            if page_type == "work":
                edition = parse_qs(query).get("edition", [""])[0]
                return "work", key, key, (m.group(1) if (m := _EDITION_PARAM.fullmatch(edition)) else "")
            if page_type == "edition":
                return "edition", key, "", key
            return page_type, quote(key, safe=_SAFE), "", ""
    return "other", quote(handler, safe=_SAFE), "", ""


def agent(user_agent: str | None, hhcl: str | None, protocol: str | None) -> str:
    """``u``, ``a`` or ``s``. ``protocol`` is the client's, e.g. ``HTTP/2.0``, which only a proxy in front can tell."""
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
        return "x"
    if not referer_host:
        return "x"
    if referer_host in (host, "localhost", "openlibrary.org") or referer_host.endswith(".openlibrary.org"):
        return "i"
    return "s" if _SEARCH_ENGINES.search(referer_host) else "e"


def window_key(now: datetime) -> str:
    now = now.astimezone(UTC)
    return KEY_PREFIX + now.replace(minute=now.minute - now.minute % WINDOW_MINUTES).strftime("%Y%m%d%H%M")


def field(path: str, query: str, handler: str, headers: Mapping[str, str], cookies: Mapping[str, str], logged_in: bool) -> str:
    """The hash field for a page view; ``headers`` keys are lower case."""
    host = headers.get("host", "").split(":")[0].lower()
    parts = (
        *page(path, query, handler),
        agent(headers.get("user-agent"), headers.get("x-hhcl"), headers.get("x-ol-protocol")),
        "1" if logged_in else "0",
        "1" if cookies.get("ol_js") else "0",
        referer(headers.get("referer"), host),
    )
    return "|".join(parts)


class _Buffer:
    """This process's counts not yet sent to Valkey, and the thread that sends them."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.counts: Counter[tuple[str, str]] = Counter()
        self.pid: int | None = None
        self.client: redis.Redis | None = None

    def add(self, key: str, field: str, url: str) -> None:
        with self.lock:
            if self.pid != os.getpid():  # a forked worker inherits no thread, nor its parent's client
                self._start(url)
            self.counts[key, field] += 1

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
            pipe = client.pipeline(transaction=False)
            for (key, field), n in counts.items():
                pipe.hincrby(key, field, n)
            for key in {key for key, _ in counts}:
                pipe.expire(key, TTL_SECS, nx=True)
            pipe.execute()
        except (redis.RedisError, OSError) as e:
            dropped = sum(counts.values())
            DROPPED.inc(dropped)
            logger.warning("Couldn't send %d page views to Valkey (%s: %s); dropped them", dropped, type(e).__name__, e)


_buffer = _Buffer()


def valkey_url() -> str | None:
    """The Valkey to count page views in, or None when counting is off: the ``count_page_views`` setting, with
    ``async_cache_url`` a Valkey server."""
    try:
        settings = get_settings()
    except RuntimeError:  # a script that never loaded the settings
        return None
    if settings.count_page_views and async_cache.is_redis_url(settings.async_cache_url):
        return settings.async_cache_url
    return None


def count(
    *,
    method: str,
    status: str,
    content_type: str,
    path: str,
    query: str,
    handler: str,
    headers: Mapping[str, str],
    cookies: Mapping[str, str],
    logged_in: bool,
    now: datetime | None = None,
) -> None:
    """Count the request if it's a page view and counting is on; ``headers`` keys are lower case."""
    if not is_page_view(method, status, content_type, path, headers) or not (url := valkey_url()):
        return
    _buffer.add(window_key(now or datetime.now(UTC)), field(path, query, handler, headers, cookies, logged_in), url)
