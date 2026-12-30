from collections import Counter
from datetime import UTC, datetime
from types import SimpleNamespace

import fakeredis
import pytest
import web
from prometheus_client import CollectorRegistry

from openlibrary.utils import pageviews, prometheus
from openlibrary.utils.sentry import InfogamiRoute

BROWSER = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


WORK, EDITION = "/works/OL{work_id}W/{title}", "/books/OL{edition_id}M/{title}"


@pytest.mark.parametrize(
    ("path", "query", "handler", "expected"),
    [
        ("/", "", "/", ("home", "", "", "")),
        ("/search", "q=secret+query", "/search", ("search", "", "", "")),
        ("/search/inside", "q=x", "/search/inside", ("search", "inside", "", "")),
        ("/works/OL1W/The_Title", "", WORK, ("work", "OL1W", "OL1W", "")),
        ("/works/OL1W/The_Title", "edition=key%3A%2Fbooks%2FOL2M", WORK, ("work", "OL1W", "OL1W", "OL2M")),
        ("/works/OL1W/The_Title", "edition=ia%3Afoo00bar", WORK, ("work", "OL1W", "OL1W", "")),
        ("/works/OL1W/The_Title", "edition=/books/OL" + "1" * 50 + "M", WORK, ("work", "OL1W", "OL1W", "")),
        ("/books/OL2M/The_Title", "", EDITION, ("edition", "OL2M", "", "OL2M")),
        ("/people/OL9W/lists/OL4L/Favourites", "", "/people/{username}/lists/{list_id}/{title}", ("list", "OL4L", "", "")),
        ("/subjects/place:paris", "", "/subjects/{key}", ("subject", "place:paris", "", "")),
        ("/subjects/a|b", "", "/subjects/{key}", ("subject", "a%7Cb", "", "")),
        ("/subjects/" + "x" * 500, "", "/subjects/{key}", ("subject", "x" * 100, "", "")),
        # other pages of a record
        ("/works/OL1W/The_Title/edit", "", WORK + "/edit", ("other", WORK + "/edit", "", "")),
        ("/works/OL1W/The_Title", "m=history", WORK + "?m=history", ("other", WORK + "?m=history", "", "")),
        ("/books/OL2M/The_Title", "v=3", EDITION, ("other", EDITION, "", "")),
    ],
)
def test_page(path, query, handler, expected):
    assert pageviews.page(path, query, handler) == expected


LIST_PAGE = r"((?:/people/[^/]+)?/(?:lists|series)/OL\d+L)"
SUBJECT_PAGE = "(/subjects/[^/]+)"


@pytest.mark.parametrize(
    ("route", "requested_path", "expected"),
    [
        (InfogamiRoute("<other>", path="/works/OL1W"), "/works/OL1W/Title", "work"),
        (InfogamiRoute("<other>", path="/books/OL2M"), "/books/OL2M/Title", "edition"),
        (InfogamiRoute("<other>", path="/authors/OL3A"), "/authors/OL3A/Name", "author"),
        (InfogamiRoute(LIST_PAGE, path="/people/alice/lists/OL4L"), "/people/alice/lists/OL4L/Favourites", "list"),
        (InfogamiRoute(LIST_PAGE, path="/series/OL5L"), "/series/OL5L/Harry_Potter", "list"),
        (InfogamiRoute(SUBJECT_PAGE, path="/subjects/history"), "/subjects/history", "subject"),
        (InfogamiRoute("<other>", mode="history", path="/works/OL1W"), "/works/OL1W/Title", "other"),
    ],
)
def test_page_types_match_the_route_templates_web_py_reports(monkeypatch, route, requested_path, expected):
    monkeypatch.setattr(prometheus.infogami_app, "pages", {LIST_PAGE: {}, SUBJECT_PAGE: {}})
    assert pageviews.page(requested_path, "", prometheus.infogami_route_name(route, requested_path))[0] == expected


@pytest.mark.parametrize(
    ("user_agent", "hhcl", "protocol", "expected"),
    [
        (BROWSER, None, None, "u"),
        (BROWSER, None, "HTTP/2.0", "u"),
        (BROWSER, "1", "HTTP/2.0", "a"),
        (BROWSER, None, "HTTP/1.1", "a"),
        ("Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)", None, "HTTP/2.0", "s"),
        (None, None, None, "s"),
    ],
)
def test_agent(user_agent, hhcl, protocol, expected):
    assert pageviews.agent(user_agent, hhcl, protocol) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "n"),
        ("https://openlibrary.org/search?q=x", "i"),
        ("https://testing.openlibrary.org/", "i"),
        ("http://localhost:8080/", "i"),
        ("https://www.google.com/", "s"),
        ("https://duckduckgo.com/", "s"),
        ("https://en.wikipedia.org/wiki/Book", "e"),
        ("not a url", "x"),
        ("http://[bad", "x"),
    ],
)
def test_referer(value, expected):
    assert pageviews.referer(value, "localhost") == expected


def test_window_key_is_the_start_of_the_5_minute_window():
    assert pageviews.window_key(datetime(2026, 12, 14, 15, 9, 59, tzinfo=UTC)) == "pv:5m:202612141505"


@pytest.mark.parametrize(
    ("method", "status", "content_type", "path", "headers", "expected"),
    [
        ("GET", "200", "text/html; charset=utf-8", "/", {}, True),
        # through the service worker
        ("GET", "200", "text/html", "/", {"sec-fetch-mode": "navigate", "sec-fetch-dest": "empty"}, True),
        ("HEAD", "200", "text/html", "/", {}, False),
        ("GET", "404", "text/html", "/", {}, False),
        ("GET", "200", "application/json", "/", {}, False),
        ("GET", "200", "text/html", "/static/offline.html", {}, False),
        ("GET", "200", "text/html", "/verify_human", {}, False),
        ("GET", "200", "text/html", "/partials/x", {"sec-fetch-mode": "cors", "sec-fetch-dest": "empty"}, False),
        ("GET", "200", "text/html", "/", {"sec-fetch-mode": "navigate", "sec-fetch-dest": "iframe"}, False),
        ("GET", "200", "text/html", "/", {"sec-purpose": "prefetch;prerender"}, False),
    ],
)
def test_is_page_view(method, status, content_type, path, headers, expected):
    assert pageviews.is_page_view(method, status, content_type, path, headers) is expected


URL = "redis://valkey"
W1, W2 = "pv:5m:202612141505", "pv:5m:202612141510"


@pytest.fixture
def buffer(monkeypatch):
    buffer = pageviews._Buffer()
    buffer.client = fakeredis.FakeRedis(server=fakeredis.FakeServer())
    monkeypatch.setattr(buffer, "_start", lambda url: setattr(buffer, "pid", pageviews.os.getpid()))
    monkeypatch.setattr(pageviews, "_buffer", buffer)
    return buffer


def test_flush_counts_spiders_in_full_and_a_visitor_once_per_page_and_window(buffer):
    field, alice, bob = "work|OL1W|OL1W||u|0|n", "1.2.3.4|Firefox|work|OL1W|OL1W|", "5.6.7.8|Firefox|work|OL1W|OL1W|"
    for _ in range(3):
        buffer.add(W1, field, URL, alice)
    buffer.add(W1, field, URL, bob)
    buffer.add(W1, "work||||s|0|n", URL, None)
    buffer.add(W1, "work||||s|0|n", URL, None)
    buffer.flush()
    buffer.add(W1, "work|OL1W|OL1W||u|0|i", URL, alice)  # a reload, sent in a later flush
    buffer.add(W2, field, URL, alice)  # the next window
    buffer.flush()
    pageviews._Buffer()._send(buffer.client, Counter({(W1, field, bob): 1}))  # another process shares the salt

    valkey = buffer.client
    assert valkey.hgetall(W1) == {field.encode(): b"2", b"work||||s|0|n": b"2"}
    assert 0 < valkey.ttl(W1) <= pageviews.TTL_SECS
    assert valkey.hgetall(W2) == {field.encode(): b"1"}
    seen = valkey.smembers("pv:seen:202612141505")
    assert len(seen) == 2
    assert not any(b"1.2.3.4" in member for member in seen)
    assert 0 < valkey.ttl("pv:seen:202612141505") <= pageviews.SEEN_TTL_SECS


def test_flush_drops_the_counts_when_valkey_fails(buffer):
    dropped = pageviews.DROPPED._value.get()
    buffer.client = fakeredis.FakeRedis(server=(server := fakeredis.FakeServer()))
    buffer.add(W1, "home||||u|0|n", URL, "1.2.3.4|Firefox|home|||")
    server.connected = False
    buffer.flush()
    server.connected = True
    buffer.flush()

    assert buffer.client.keys() == []
    assert pageviews.DROPPED._value.get() == dropped + 1


@pytest.fixture
def counting(buffer, monkeypatch):
    monkeypatch.setattr(pageviews, "get_settings", lambda: SimpleNamespace(async_cache_url=URL))
    return buffer


def counted(buffer):
    assert all(key.startswith(pageviews.KEY_PREFIX) for key, _, _ in buffer.counts)
    return {field: n for (_, field, _), n in buffer.counts.items()}


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(prometheus, "find_infogami_route", lambda: InfogamiRoute("<other>"))
    monkeypatch.setattr(prometheus, "infogami_route_name", lambda route, requested_path: "/works/OL{work_id}W/{title}")

    class work:
        def GET(self, *args):
            web.header("Content-Type", "text/html; charset=utf-8")
            web.ctx.env = {}  # as rendering a page can
            return "a work"

    class data:
        def GET(self, *args):
            web.header("Content-Type", "application/json")
            return "{}"

    app = web.application((r"/works/OL\d+W(?:/.*)?", "work", "/data", "data"), {"work": work, "data": data})
    instrumentation = prometheus.request_metrics("webpy", registry=CollectorRegistry())
    app.add_processor(prometheus.WebPyPrometheusProcessor(instrumentation))
    return app


def test_webpy_counts_page_views(app, counting):
    env = {
        "HTTP_USER_AGENT": BROWSER,
        "HTTP_X_OL_PROTOCOL": "HTTP/2.0",
        "HTTP_REFERER": "https://duckduckgo.com/",
        "HTTP_HOST": "openlibrary.org",
        "HTTP_X_FORWARDED_FOR": "203.0.113.9",
    }
    app.request("/works/OL1W/Title?edition=key%3A%2Fbooks%2FOL2M", env=env)
    app.request("/works/OL1W/Title?edition=key%3A%2Fbooks%2FOL2M", env=env)
    app.request("/works/OL1W/Title", env={**env, "HTTP_USER_AGENT": "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"})
    app.request("/data", env=env)
    app.request("/works/OL1W/Title", method="POST", env=env)

    assert counted(counting) == {"work|OL1W|OL1W|OL2M|u|0|s": 2, "work||||s|0|s": 1}
    # Users are deduplicated by IP, user agent and page; spiders aren't
    assert {field: visitor for _, field, visitor in counting.counts} == {
        "work|OL1W|OL1W|OL2M|u|0|s": "203.0.113.9|" + BROWSER + "|work|OL1W|OL1W|OL2M",
        "work||||s|0|s": None,
    }


def test_fastapi_counts_its_own_pages_but_not_those_it_proxies(counting):
    from fastapi import FastAPI  # noqa: PLC0415
    from fastapi.responses import HTMLResponse  # noqa: PLC0415
    from fastapi.testclient import TestClient  # noqa: PLC0415
    from prometheus_fastapi_instrumentator import Instrumentator  # noqa: PLC0415

    fastapi_app = FastAPI()

    @fastapi_app.get("/search", response_class=HTMLResponse)
    def search():
        return "results"

    @fastapi_app.get(prometheus.WEBPY_PROXY_HANDLER, response_class=HTMLResponse)
    def proxied(path: str):
        return "from web.py"

    Instrumentator(should_group_status_codes=False).add(prometheus.request_metrics("fastapi", registry=CollectorRegistry())).instrument(fastapi_app)
    client = TestClient(fastapi_app)
    client.get("/search?q=secret", headers={"User-Agent": BROWSER})
    client.get("/works/OL1W", headers={"User-Agent": BROWSER})

    assert counted(counting) == {"search||||u|0|n": 1}


def test_webpy_counts_an_edition_view_under_the_work_its_page_sends(counting, monkeypatch):
    monkeypatch.setattr(prometheus, "find_infogami_route", lambda: InfogamiRoute("<other>"))
    monkeypatch.setattr(prometheus, "infogami_route_name", lambda route, requested_path: EDITION)

    class edition:
        def GET(self, olid):
            web.header("Content-Type", "text/html; charset=utf-8")
            web.header(pageviews.WORK_HEADER, {"OL1M": "OL1W", "OL2M": "/works/OL2W"}.get(olid, ""))
            return "an edition"

    app = web.application((r"/books/(OL\d+M)/.*", "edition"), {"edition": edition})
    app.add_processor(prometheus.WebPyPrometheusProcessor(prometheus.request_metrics("webpy", registry=CollectorRegistry())))
    for olid in ("OL1M", "OL2M", "OL3M"):
        app.request(f"/books/{olid}/Title", env={"HTTP_USER_AGENT": BROWSER, "HTTP_X_OL_PROTOCOL": "HTTP/2.0"})

    # A header that isn't a work's ID is ignored
    assert counted(counting) == {"edition|OL1M|OL1W|OL1M|u|0|n": 1, "edition|OL2M||OL2M|u|0|n": 1, "edition|OL3M||OL3M|u|0|n": 1}
