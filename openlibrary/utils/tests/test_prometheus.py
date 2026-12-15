import pytest
import web
from prometheus_client import REGISTRY, CollectorRegistry

from infogami.utils import stats
from openlibrary.utils import prometheus, server_timing
from openlibrary.utils.request_context import Visitor, set_context_from_legacy_web_py, visitor
from openlibrary.utils.sentry import InfogamiRoute

SEED_LISTS = r"(/(?:people|books|works|authors|subjects)/[^/]+)/lists"
RECENT_CHANGE = r"/recentchanges/\d\d\d\d/\d\d/\d\d/[^/]*/(\d+)"


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("/advancedsearch", "/advancedsearch", "/advancedsearch"),
        ("/", "/", "/"),
        (r"/works/OL(\d+)W/notes", "/works/OL1W/notes", "/works/OL{work_id}W/notes"),
        (r"(/works/OL\d+W|/books/OL\d+M)/widget", "/books/OL1M/widget", "/books/OL{edition_id}M/widget"),
        (r"((?:/people/[^/]+)?/(?:lists|series)/OL\d+L)/editions", "/people/foo/lists/OL1L/editions", "/people/{username}/lists/{list_id}/editions"),
        (r"((?:/people/[^/]+)?/(?:lists|series)/OL\d+L)/editions", "/series/OL1L/editions", "/series/{list_id}/editions"),
        (r"/people/([^/]+)/books/already-read/year/([0-9]+)", "/people/x/books/already-read/year/2024", "/people/{username}/books/already-read/year/{key}"),
        (r"/borrow/ia/(.*)", "/borrow/ia/foo00bar", "/borrow/ia/{key:path}"),
        (r"/(oclc|lccn|ia|OCLC|LCCN|IA)/([^/]*)(/.*)?", "/ia/foo/bar", "/ia/{key}/{key2:path}"),
        (r"/admin(?:/.*)?", "/admin", "/admin"),
        ("/sw.js", "/sw.js", "/sw.js"),  # an unescaped dot is not a parameter
        (r"((?:/people/[^/]+)?/(?:lists|series)/OL\d+L)/preview.png", "/people/foo/lists/OL1L/preview.png", "/people/{username}/lists/{list_id}/preview.png"),
        ("/data/ol_dump(_editions|_works)_latest.txt.gz", "/data/ol_dump_editions_latest.txt.gz", "/data/ol_dump_editions_latest.txt.gz"),
        (r"(?<=x)/lookbehind", "/lookbehind", r"(?<=x)/lookbehind"),  # unsupported: the pattern itself
        # adjacent variable parts are one parameter
        (r"/recentchanges/(\d\d\d\d(?:/\d\d)?(?:/\d\d)?)(/[^/]*)?", "/recentchanges/2026", "/recentchanges/{key}"),
        (r"/recentchanges/(\d\d\d\d(?:/\d\d)?(?:/\d\d)?)(/[^/]*)?", "/recentchanges/2026/10/29/merge-authors", "/recentchanges/{key}/{key2}/{key3}/{key4}"),
        (r"/recentchanges/\d\d\d\d/\d\d/\d\d/[^/]*/(\d+)", "/recentchanges/2026/10/29/merge-authors/1", "/recentchanges/{key}/{key2}/{key3}/{key4}/{key5}"),
        (r"/recentchanges(/[^/0-9][^/]*)", "/recentchanges/merge-authors", "/recentchanges/{key}"),
        # a generic part that matched an OLID is named as if the route said OL\d+W
        (r"(/(?:people|books|works|authors|subjects)/[^/]+)/lists", "/works/OL1W/lists", "/works/OL{work_id}W/lists"),
        (r"(/(?:people|books|works|authors|subjects)/[^/]+)/lists", "/subjects/love/lists", "/subjects/{key}/lists"),
        ("(/books/.*)/daisy", "/books/OL1M/daisy", "/books/OL{edition_id}M/daisy"),
        (r"/lists/([^/]+)", "/lists/OL1L", "/lists/{list_id}"),
    ],
)
def test_route_template(pattern, path, expected):
    assert prometheus.route_template(pattern, path) == expected


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("/books/OL1M", "/books/OL{edition_id}M"),
        ("/works/OL1W", "/works/OL{work_id}W"),
        ("/authors/OL1A", "/authors/OL{author_id}A"),
        ("/lists/OL1L", "/lists/{list_id}"),
        ("/works/OL1W/Some_Title", "/works/OL{work_id}W/{title}"),
        ("/people/openlibrary", "/people/{username}"),
        ("/about/help", "/{key:path}"),
    ],
)
def test_key_template(key, expected):
    assert prometheus._key_template(key) == expected


def test_with_title_puts_back_the_readable_url_slug():
    assert prometheus._with_title("/books/OL{edition_id}M", "/books/OL1M", "/books/OL1M/Some_Title") == "/books/OL{edition_id}M/{title}"
    assert prometheus._with_title("/works/OL{work_id}W/edit", "/works/OL1W/edit", "/works/OL1W/Title/edit") == "/works/OL{work_id}W/{title}/edit"
    assert prometheus._with_title("/search", "/search", "/search") == "/search"


@pytest.mark.parametrize(
    ("route", "requested_path", "expected"),
    [
        (InfogamiRoute(r"/works/OL(\d+)W/notes", encoding="json", path="/works/OL1W/notes.json"), "/works/OL1W/notes.json", "/works/OL{work_id}W/notes.json"),
        # /addbook changes the path to the new book's; the route was found before it did
        (InfogamiRoute("/addbook", path="/addbook"), "/addbook", "/addbook"),
        (InfogamiRoute("^/books/[^/]*$", path="/books/OL1M"), "/books/OL1M/Some_Title", "/books/OL{edition_id}M/{title}"),
        (InfogamiRoute("^/books/[^/]*$", mode="edit", path="/books/OL1M"), "/books/OL1M/Some_Title", "/books/OL{edition_id}M/{title}?m=edit"),
        (InfogamiRoute("<other>", path="/people/openlibrary"), "/people/openlibrary", "/people/{username}"),
        (InfogamiRoute(SEED_LISTS, path="/works/OL1W/lists"), "/works/OL1W/Some_Title/lists", "/works/OL{work_id}W/{title}/lists"),
        (
            InfogamiRoute(RECENT_CHANGE, path="/recentchanges/2026/10/29/merge-authors/1"),
            "/recentchanges/2026/10/29/merge-authors/1",
            "/recentchanges/{key}/{key2}/{key3}/{key4}/{key5}",
        ),
    ],
)
def test_infogami_route_name(monkeypatch, route, requested_path, expected):
    monkeypatch.setattr(prometheus.infogami_app, "pages", {r"/works/OL(\d+)W/notes": {}, "/addbook": {}, SEED_LISTS: {}, RECENT_CHANGE: {}})
    assert prometheus.infogami_route_name(route, requested_path) == expected


def test_fastapi_routes_name_webpy_requests():
    assert prometheus.fastapi_route_name("GET", "/works/OL1W/editions.json") == "/works/OL{work_id}W/editions.json"
    assert prometheus.fastapi_route_name("GET", "/people/foo/lists/OL1L.json") == "/people/{username}/lists/{list_id}.json"
    assert prometheus.fastapi_route_name("GET", "/not-a-fastapi-route") is None


@pytest.fixture
def registry():
    return CollectorRegistry()


@pytest.fixture
def app(registry, monkeypatch):
    monkeypatch.setattr(prometheus, "find_infogami_route", lambda: InfogamiRoute("<other>"))
    monkeypatch.setattr(prometheus, "infogami_route_name", lambda route, requested_path: "/things/{key}")

    class thing:
        def GET(self, name=""):
            if name == "missing":
                raise web.notfound()
            if name == "old":
                raise web.seeother("/things/new")
            web.header("Content-Type", "text/html; charset=utf-8")
            if name == "librarian":  # as setup_contextvars and then the page header would
                visitor.set(Visitor(user_key="/people/alice", is_librarian=True))
            if name == "backends":
                for stat in ("memcache.get", "memcache.get_multi", "infobase"):
                    stats.begin(stat)
                    stats.end()
                stats.begin("archive.org")  # as ia.get_api_response does
                with server_timing.timed("ia-metadata"):
                    pass
                stats.end()
                with server_timing.timed("solr"):  # as the Solr client does, even via async_bridge
                    pass
                with server_timing.timed("render-jinja"):  # not a backend
                    pass
            return "hello"

        def POST(self, name=""):
            web.ctx.path = "/authors/OL1A"  # as /addauthor does
            return "created"

    app = web.application(("/things/(.*)", "thing", "/works/OL1W/editions.json", "thing"), {"thing": thing})
    instrumentation = prometheus.request_metrics("webpy", registry=registry)
    assert instrumentation
    app.add_processor(prometheus.WebPyPrometheusProcessor(instrumentation))
    app.add_processor(web.loadhook(prometheus.capture_infogami_route))
    return app


def requests_total(registry, handler, status="200", visitor="anonymous", response_type="html"):
    labels = {"method": "GET", "status": status, "handler": handler, "server": "webpy", "visitor": visitor, "response_type": response_type}
    return registry.get_sample_value("http_requests_total", labels)


def test_webpy_records_fastapi_metrics(app, registry):
    app.request("/things/a")
    app.request("/things/b")
    app.request("/things/missing")

    assert requests_total(registry, "/things/{key}") == 2
    assert requests_total(registry, "/things/{key}", status="404") == 1
    labels = {"method": "GET", "handler": "/things/{key}", "server": "webpy", "visitor": "anonymous", "response_type": "html"}
    assert registry.get_sample_value("http_request_duration_seconds_count", labels) == 3
    assert registry.get_sample_value("http_request_duration_seconds_bucket", labels | {"le": "60.0"}) == 3
    assert registry.get_sample_value("http_response_size_bytes_sum", {"handler": "/things/{key}", "server": "webpy"}) >= 2 * len("hello")


def test_webpy_uses_the_fastapi_route_name(app, registry):
    app.request("/works/OL1W/editions.json")
    assert requests_total(registry, "/works/OL{work_id}W/editions.json") == 1


def test_webpy_finds_the_route_before_the_handler_changes_the_path(app, registry, monkeypatch):
    monkeypatch.setattr(prometheus, "find_infogami_route", lambda: InfogamiRoute(web.ctx.path))
    monkeypatch.setattr(prometheus, "infogami_route_name", lambda route, requested_path: route.route)
    app.request("/things/new", method="POST")
    labels = {"method": "POST", "status": "200", "handler": "/things/new", "server": "webpy", "visitor": "anonymous", "response_type": "other"}
    assert registry.get_sample_value("http_requests_total", labels) == 1


def test_webpy_skips_excluded_handlers(app, registry, monkeypatch):
    monkeypatch.setattr(prometheus, "infogami_route_name", lambda route, requested_path: "/metrics")
    app.request("/things/a")
    assert requests_total(registry, "/metrics") is None


@pytest.mark.parametrize(("path", "label"), [("/things/a", "anonymous"), ("/things/librarian", "librarian")])
def test_webpy_records_the_visitor(app, registry, path, label):
    # A previous request's visitor, which mustn't be counted for this one
    token = visitor.set(Visitor(user_key="/people/previous", is_librarian=True))
    try:
        app.request(path)
    finally:
        visitor.reset(token)

    assert requests_total(registry, "/things/{key}", visitor=label) == 1
    labels = {"method": "GET", "handler": "/things/{key}", "server": "webpy", "visitor": label, "response_type": "html"}
    assert registry.get_sample_value("http_request_duration_seconds_count", labels) == 1


def test_webpy_labels_bots_from_the_request_context(app, registry):
    def setup_contextvars():  # as openlibrary/plugins/openlibrary/code.py does
        web.ctx.site = None
        set_context_from_legacy_web_py()

    app.add_processor(web.loadhook(setup_contextvars))
    app.request("/things/a", env={"HTTP_USER_AGENT": "Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)"})
    assert requests_total(registry, "/things/{key}", visitor="bot") == 1


def ai_agent_total(registry, agent, kind, server="webpy", response_type="html"):
    labels = {"agent": agent, "kind": kind, "server": server, "response_type": response_type}
    return registry.get_sample_value("ol_ai_agent_requests_total", labels)


@pytest.mark.parametrize(
    ("user_agent", "agent", "kind"),
    [
        ("Mozilla/5.0 AppleWebKit/537.36; compatible; ChatGPT-User/1.0; +https://openai.com/bot", "chatgpt-user", "user"),
        ("Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; OAI-SearchBot/1.0", "oai-searchbot", "search"),
        ("Mozilla/5.0 (compatible; GPTBot/1.2; +https://openai.com/gptbot)", "gptbot", "training"),
    ],
)
def test_webpy_counts_ai_agents(app, registry, user_agent, agent, kind):
    def setup_contextvars():  # as openlibrary/plugins/openlibrary/code.py does
        web.ctx.site = None
        set_context_from_legacy_web_py()

    app.add_processor(web.loadhook(setup_contextvars))
    app.request("/things/a", env={"HTTP_USER_AGENT": user_agent})
    assert ai_agent_total(registry, agent, kind) == 1


def test_webpy_does_not_count_a_browser_as_an_ai_agent(app, registry):
    def setup_contextvars():
        web.ctx.site = None
        set_context_from_legacy_web_py()

    app.add_processor(web.loadhook(setup_contextvars))
    app.request("/things/a", env={"HTTP_USER_AGENT": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Firefox/120.0"})
    assert not [s for m in registry.collect() if m.name == "ol_ai_agent_requests" for s in m.samples if s.name.endswith("_total")]


@pytest.mark.parametrize(
    ("status", "content_type", "expected"),
    [
        ("303", "text/html", "redirect"),  # web.py's redirects say text/html
        ("200", "text/html; charset=utf-8", "html"),
        ("404", "text/html", "html"),
        ("200", "application/json", "json"),
        ("200", "application/ld+json", "json"),
        ("200", "application/rss+xml", "other"),
        ("304", "", "other"),
    ],
)
def test_response_type(status, content_type, expected):
    assert prometheus.response_type(status, content_type) == expected


def test_webpy_records_the_response_type(app, registry):
    app.request("/things/a")
    app.request("/things/old")

    assert requests_total(registry, "/things/{key}") == 1
    assert requests_total(registry, "/things/{key}", status="303", response_type="redirect") == 1


def backend_sample(name, server, backend):
    return REGISTRY.get_sample_value(name, {"server": server, "backend": backend}) or 0


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("infobase", "infobase"),
        ("memcache", "memcache"),
        ("memcache.set_multi", "memcache"),
        ("valkey", "valkey"),
        ("db", "db"),
        ("db-legacy", "db"),
        ("db-checkout", None),
        ("solr", "solr"),
        ("ia", "ia"),
        ("ia-loans", "ia"),
        ("archive.org", None),  # timed as ia-metadata too
        ("render-templetor", None),
        ("webpy-proxy", None),
        ("blocking", None),
        ("get_blog_feeds", None),
    ],
)
def test_backend(name, expected):
    assert prometheus.backend(name) == expected


def test_record_backend_times_observes_each_backend_once_per_request():
    before = {
        b: (backend_sample("ol_request_backend_seconds_count", "fastapi", b), backend_sample("ol_request_backend_calls_total", "fastapi", b))
        for b in ("db", "solr")
    }
    sum_before = backend_sample("ol_request_backend_seconds_sum", "fastapi", "db")

    prometheus.record_backend_times("fastapi", [("db", 2, 0.003), ("db-legacy", 1, 0.002), ("solr", 1, 0.01), ("render-jinja", 1, 0.5)])

    assert backend_sample("ol_request_backend_seconds_count", "fastapi", "db") == before["db"][0] + 1
    assert backend_sample("ol_request_backend_calls_total", "fastapi", "db") == before["db"][1] + 3
    assert backend_sample("ol_request_backend_seconds_sum", "fastapi", "db") == pytest.approx(sum_before + 0.005)
    assert backend_sample("ol_request_backend_seconds_count", "fastapi", "solr") == before["solr"][0] + 1
    assert backend_sample("ol_request_backend_calls_total", "fastapi", "solr") == before["solr"][1] + 1


def test_webpy_records_backend_times(app):
    backends = ("memcache", "infobase", "ia", "solr")
    before = {b: (backend_sample("ol_request_backend_seconds_count", "webpy", b), backend_sample("ol_request_backend_calls_total", "webpy", b)) for b in backends}

    app.request("/things/backends")
    app.request("/things/a")  # no backend calls: nothing recorded

    assert {b: backend_sample("ol_request_backend_seconds_count", "webpy", b) - before[b][0] for b in backends} == dict.fromkeys(backends, 1)
    calls = {b: backend_sample("ol_request_backend_calls_total", "webpy", b) - before[b][1] for b in backends}
    assert calls == {"memcache": 2, "infobase": 1, "ia": 1, "solr": 1}
    assert server_timing._current.get() is None  # reset after the request
