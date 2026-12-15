from datetime import UTC, datetime, timedelta, timezone

import pytest
import redis
import web
from prometheus_client import CollectorRegistry

from openlibrary.utils import pageviews, prometheus
from openlibrary.utils.sentry import InfogamiRoute

BROWSER = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


@pytest.mark.parametrize(
    ("path", "query", "expected"),
    [
        ("/", "", ("home", "", "", "")),
        ("/search", "q=secret+query", ("search", "", "", "")),
        ("/search/inside", "q=x", ("search", "inside", "", "")),
        ("/works/OL1W", "", ("work", "OL1W", "OL1W", "")),
        ("/works/OL1W/The_Title", "edition=key%3A%2Fbooks%2FOL2M", ("work", "OL1W", "OL1W", "OL2M")),
        ("/works/OL1W/The_Title", "edition=ia%3Afoo00bar", ("work", "OL1W", "OL1W", "")),
        ("/books/OL2M/The_Title", "", ("edition", "OL2M", "", "OL2M")),
        ("/authors/OL3A/Someone", "", ("author", "OL3A", "", "")),
        ("/people/alice/lists/OL4L/Favourites", "", ("list", "OL4L", "", "")),
        ("/subjects/place:paris", "", ("subject", "place:paris", "", "")),
        ("/subjects/a|b", "", ("subject", "a%7Cb", "", "")),
        # other pages of a record, by the route that served them
        ("/works/OL1W/The_Title/edit", "", ("other", "/route", "", "")),
        ("/works/OL1W/editions", "", ("other", "/route", "", "")),
        ("/subjects/love/lists", "", ("other", "/route", "", "")),
        ("/trending/daily", "", ("other", "/route", "", "")),
    ],
)
def test_page(path, query, expected):
    assert pageviews.page(path, query, "/route") == expected


def test_page_encodes_the_route_template():
    assert pageviews.page("/x", "", "/trending/{key}") == ("other", "/trending/{key}", "", "")


@pytest.mark.parametrize(
    ("user_agent", "hhcl", "protocol", "expected"),
    [
        (BROWSER, None, None, "u"),
        (BROWSER, None, "HTTP/2.0", "u"),
        (BROWSER, "0", "HTTP/3.0", "u"),
        (BROWSER, "1", "HTTP/2.0", "a"),
        (BROWSER, None, "HTTP/1.1", "a"),
        ("Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)", None, "HTTP/2.0", "s"),
        ("", None, "HTTP/2.0", "s"),
        (None, None, None, "s"),
    ],
)
def test_agent(user_agent, hhcl, protocol, expected):
    assert pageviews.agent(user_agent, hhcl, protocol) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "n"),
        ("", "n"),
        ("https://openlibrary.org/search?q=x", "i"),
        ("https://testing.openlibrary.org/", "i"),
        ("http://localhost:8080/", "i"),
        ("https://www.google.com/", "s"),
        ("https://www.google.co.uk/", "s"),
        ("https://duckduckgo.com/", "s"),
        ("https://en.wikipedia.org/wiki/Book", "e"),
        ("https://chatgpt.com/", "e"),
        ("not a url", "x"),
        ("http://[bad", "x"),
    ],
)
def test_referer(value, expected):
    assert pageviews.referer(value, "localhost") == expected


def test_window_key_is_the_utc_start_of_the_5_minute_window():
    assert pageviews.window_key(datetime(2026, 12, 14, 15, 9, 59, tzinfo=UTC)) == "pv:5m:202612141505"
    nepal = timezone(timedelta(hours=5, minutes=45))
    assert pageviews.window_key(datetime(2026, 12, 14, 20, 54, tzinfo=nepal)) == "pv:5m:202612141505"


def test_field():
    headers = {"host": "openlibrary.org", "user-agent": BROWSER, "x-ol-protocol": "HTTP/2.0", "referer": "https://www.bing.com/"}
    field = pageviews.field("/works/OL1W/Title", "", "/works/OL{work_id}W/{title}", headers, {"ol_js": "1"}, logged_in=True)
    assert field == "work|OL1W|OL1W||u|1|1|s"
    assert len(pageviews.field("/subjects/a|b", "", "/x", {}, {}, logged_in=False).split("|")) == 8


@pytest.mark.parametrize(
    ("method", "status", "content_type", "path", "headers", "expected"),
    [
        ("GET", "200", "text/html; charset=utf-8", "/", {}, True),
        ("GET", "200", "text/html", "/", {"sec-fetch-mode": "navigate", "sec-fetch-dest": "document"}, True),
        # through the service worker
        ("GET", "200", "text/html", "/", {"sec-fetch-mode": "navigate", "sec-fetch-dest": "empty"}, True),
        ("HEAD", "200", "text/html", "/", {}, False),
        ("POST", "200", "text/html", "/", {}, False),
        ("GET", "404", "text/html", "/", {}, False),
        ("GET", "303", "text/html", "/", {}, False),
        ("GET", "200", "application/json", "/", {}, False),
        ("GET", "200", "text/html", "/static/offline.html", {}, False),
        ("GET", "200", "text/html", "/partials/x", {"sec-fetch-mode": "cors", "sec-fetch-dest": "empty"}, False),
        ("GET", "200", "text/html", "/static/offline.html", {"sec-fetch-mode": "same-origin", "sec-fetch-dest": "empty"}, False),
        ("GET", "200", "text/html", "/", {"sec-fetch-mode": "navigate", "sec-fetch-dest": "iframe"}, False),
        ("GET", "200", "text/html", "/", {"sec-purpose": "prefetch;prerender"}, False),
        ("GET", "200", "text/html", "/", {"purpose": "prefetch"}, False),
    ],
)
def test_is_page_view(method, status, content_type, path, headers, expected):
    assert pageviews.is_page_view(method, status, content_type, path, headers) is expected


class FakePipeline:
    def __init__(self, client):
        self.client = client
        self.commands = []

    def hincrby(self, key, field, n):
        self.commands.append(("hincrby", key, field, n))

    def expire(self, key, secs, nx):
        self.commands.append(("expire", key, secs, nx))

    def execute(self):
        if self.client.fail:
            raise redis.ConnectionError("down")
        self.client.sent.extend(self.commands)


class FakeClient:
    def __init__(self):
        self.fail = False
        self.sent = []

    def pipeline(self, transaction):
        assert transaction is False
        return FakePipeline(self)


@pytest.fixture
def buffer(monkeypatch):
    buffer = pageviews._Buffer()
    client = FakeClient()
    monkeypatch.setattr(buffer, "_start", lambda url: setattr(buffer, "pid", pageviews.os.getpid()) or setattr(buffer, "client", client))
    monkeypatch.setattr(pageviews, "_buffer", buffer)
    return buffer


def test_flush_sends_the_summed_counts_with_an_expiry(buffer):
    buffer.add("pv:5m:202612141505", "home||||u|0|1|n", "redis://valkey")
    buffer.add("pv:5m:202612141505", "home||||u|0|1|n", "redis://valkey")
    buffer.add("pv:5m:202612141510", "work|OL1W|OL1W||u|0|1|n", "redis://valkey")
    buffer.flush()

    assert sorted(buffer.client.sent) == [
        ("expire", "pv:5m:202612141505", pageviews.TTL_SECS, True),
        ("expire", "pv:5m:202612141510", pageviews.TTL_SECS, True),
        ("hincrby", "pv:5m:202612141505", "home||||u|0|1|n", 2),
        ("hincrby", "pv:5m:202612141510", "work|OL1W|OL1W||u|0|1|n", 1),
    ]
    buffer.flush()  # nothing new
    assert len(buffer.client.sent) == 4


def test_flush_drops_the_counts_when_valkey_fails(buffer):
    dropped = pageviews.DROPPED._value.get()
    buffer.add("pv:5m:202612141505", "home||||u|0|1|n", "redis://valkey")
    buffer.client.fail = True
    buffer.flush()
    buffer.client.fail = False
    buffer.flush()

    assert buffer.client.sent == []
    assert pageviews.DROPPED._value.get() == dropped + 1


class Settings:
    def __init__(self, count_page_views, async_cache_url):
        self.count_page_views = count_page_views
        self.async_cache_url = async_cache_url


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        (Settings(True, "redis://valkey:6379/"), "redis://valkey:6379/"),
        (Settings(False, "redis://valkey:6379/"), None),
        (Settings(True, "mem://"), None),
    ],
)
def test_valkey_url(monkeypatch, settings, expected):
    monkeypatch.setattr(pageviews, "get_settings", lambda: settings)
    assert pageviews.valkey_url() == expected


def test_valkey_url_is_none_without_settings(monkeypatch):
    def not_loaded():
        raise RuntimeError("not loaded")

    monkeypatch.setattr(pageviews, "get_settings", not_loaded)
    assert pageviews.valkey_url() is None


@pytest.fixture
def counting(buffer, monkeypatch):
    monkeypatch.setattr(pageviews, "valkey_url", lambda: "redis://valkey")
    return buffer


def counted(buffer):
    assert all(key.startswith(pageviews.KEY_PREFIX) for key, _ in buffer.counts)
    return {field: n for (_, field), n in buffer.counts.items()}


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
        "HTTP_COOKIE": "ol_js=1; other=x",
        "HTTP_HOST": "openlibrary.org",
    }
    app.request("/works/OL1W/Title?edition=key%3A%2Fbooks%2FOL2M", env=env)
    app.request("/works/OL1W/Title?edition=key%3A%2Fbooks%2FOL2M", env=env)
    app.request("/data", env=env)
    app.request("/works/OL1W/Title", method="POST", env=env)

    assert counted(counting) == {"work|OL1W|OL1W|OL2M|u|0|1|s": 2}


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

    assert counted(counting) == {"search||||u|0|0|n": 1}
