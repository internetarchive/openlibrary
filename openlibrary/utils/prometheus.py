"""Per-route Prometheus request metrics, shared by FastAPI and web.py.

Both servers record the same series (``http_requests_total``,
``http_request_duration_seconds``, ...) as prometheus-fastapi-instrumentator's
``metrics.default``, told apart by a ``server`` label. The request count and per-route
latency are also labelled ``visitor`` and ``response_type``. web.py copies FastAPI's
``handler`` label, the route's path template, so an endpoint keeps its series when
it moves to FastAPI, or while both serve it; only ``server`` changes.

web.py names each request the way FastAPI would name the route serving it:

* If a FastAPI route serves the URL, its template, found by the instrumentator's own route matching.
* Otherwise the infogami route, written as a FastAPI template. ``/advancedsearch`` stays
  ``/advancedsearch``; ``/works/OL(\\d+)W/notes`` + ``.json`` becomes ``/works/OL{work_id}W/notes.json``;
  ``/books/OL1M/Some_Title`` becomes ``/books/OL{edition_id}M/{title}``.

So when porting a parameterized route, use the ``handler`` web.py reports for it as the FastAPI path.
Parameters are named ``work_id``, ``edition_id``, ``author_id`` and ``tag_id`` (``OL{work_id}W``),
``list_id`` (``{list_id}``, the whole ``OL1L``), ``username`` after ``/people/``, ``title`` for the
readable-URL slug, and ``key`` otherwise, with ``:path`` if it can contain a ``/``.

Both servers also record how long each request spent in each backend service (see ``record_backend_times``):
``ol_request_backend_seconds{server, backend}`` and ``ol_request_backend_calls_total{server, backend}``.
"""

from __future__ import annotations

import functools
import logging
import re
from re import _constants as sre  # type: ignore[attr-defined]
from re import _parser as sre_parse  # type: ignore[attr-defined]
from timeit import default_timer
from typing import TYPE_CHECKING, Literal

import web
from prometheus_client import REGISTRY, CollectorRegistry, Counter, Histogram, Summary, make_wsgi_app
from prometheus_fastapi_instrumentator import metrics, routing
from starlette.requests import Request
from starlette.responses import Response

from infogami.utils import app as infogami_app
from infogami.utils import types
from openlibrary.utils import pageviews, server_timing
from openlibrary.utils.prometheus_multiprocess import metrics_registry
from openlibrary.utils.request_context import AI_AGENT_KINDS, visitor
from openlibrary.utils.sentry import InfogamiRoute, find_infogami_route

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from fastapi import FastAPI

logger = logging.getLogger("openlibrary.prometheus")

# Buckets for http_request_duration_seconds, the only per-route latency histogram.
# (The library's high-resolution histogram has one set of counts for the whole server.)
LATENCY_BUCKETS = (0.025, 0.05, 0.1, 0.25, 0.5, 0.75, 1, 1.5, 2.5, 5, 10, 30, 60)
# metrics.default's buckets for http_request_duration_highr_seconds, kept so its series don't change
LATENCY_HIGHR_BUCKETS = (0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 1.5, 2, 2.5, 3, 3.5, 4, 4.5, 5, 7.5, 10, 30, 60)
# Regexes, searched for in the handler name, as the instrumentator does
EXCLUDED_HANDLERS = ("/health", "/metrics")
# FastAPI's catch-all route that proxies to web.py in local dev and on testing
WEBPY_PROXY_HANDLER = "/{path:path}"

# A request's total time in one backend, from a single cache hit up to many slow queries
BACKEND_BUCKETS = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5)
# No handler label, to keep the series few. The calls counter gives the mean time per call:
# rate(ol_request_backend_seconds_sum) / rate(ol_request_backend_calls_total)
BACKEND_SECONDS = Histogram(
    "ol_request_backend_seconds",
    "Time each request spent in a backend service, all its calls to it together. Only requests that called it.",
    ("server", "backend"),
    buckets=BACKEND_BUCKETS,
)
BACKEND_CALLS = Counter("ol_request_backend_calls_total", "Calls to a backend service.", ("server", "backend"))


def request_metrics(server: Literal["fastapi", "webpy"], registry: CollectorRegistry = REGISTRY) -> Callable[[metrics.Info], None] | None:
    """The request metrics, labelled ``server``. None if already registered in ``registry``.

    The same metrics as the instrumentator's ``metrics.default``, plus ``visitor`` (see ``Visitor``) and
    ``response_type`` (see ``response_type``) labels on the request count and per-route latency.
    ``metrics.default``'s labels can only have fixed values, and per-request ones aren't planned:
    https://github.com/trallnag/prometheus-fastapi-instrumentator/discussions/256

    Also counts requests from known AI agents in ``ol_ai_agent_requests_total``, labelled ``agent``, ``kind``, ``server`` and
    ``response_type``; other requests add nothing.

    Also labels this process's ``ol_backend_call_seconds`` with ``server``.
    """
    server_timing.set_server(server)
    try:
        total = Counter(
            "http_requests_total",
            "Total number of requests by method, status and handler.",
            ("method", "status", "handler", "server", "visitor", "response_type"),
            registry=registry,
        )
        ai_agent_total = Counter(
            "ol_ai_agent_requests_total",
            "Requests from known AI agents, by agent and kind (user, search or training).",
            ("agent", "kind", "server", "response_type"),
            registry=registry,
        )
        in_size = Summary("http_request_size_bytes", "Content length of incoming requests by handler.", ("handler", "server"), registry=registry)
        out_size = Summary("http_response_size_bytes", "Content length of outgoing responses by handler.", ("handler", "server"), registry=registry)
        latency_highr = Histogram(
            "http_request_duration_highr_seconds", "Latency of all requests, with many buckets.", buckets=LATENCY_HIGHR_BUCKETS, registry=registry
        )
        latency = Histogram(
            "http_request_duration_seconds",
            "Latency by handler.",
            ("method", "handler", "server", "visitor", "response_type"),
            buckets=LATENCY_BUCKETS,
            registry=registry,
        )
    except ValueError as e:
        if metrics._is_duplicated_time_series(e):
            return None
        raise

    def instrumentation(info: metrics.Info) -> None:
        handler = info.modified_handler
        label = v.label if (v := visitor.get()) else "anonymous"
        kind = response_type(info.modified_status, info.response.headers.get("content-type", "") if info.response else "")
        total.labels(info.method, info.modified_status, handler, server, label, kind).inc()
        if (v := visitor.get()) and v.ai_agent:
            ai_agent_total.labels(v.ai_agent, AI_AGENT_KINDS[v.ai_agent], server, kind).inc()
        in_size.labels(handler, server).observe(int(info.request.headers.get("Content-Length", 0)))
        out_size.labels(handler, server).observe(int(info.response.headers.get("Content-Length", 0)) if info.response else 0)
        latency_highr.observe(info.modified_duration)
        latency.labels(info.method, handler, server, label, kind).observe(info.modified_duration)
        if server == "webpy" or handler != WEBPY_PROXY_HANDLER:  # web.py counts the pages it serves through FastAPI
            try:
                pageviews.count(
                    method=info.method,
                    status=info.modified_status,
                    content_type=info.response.headers.get("content-type", "") if info.response else "",
                    path=info.request.scope["path"],
                    query=info.request.scope.get("query_string", b"").decode("latin-1"),
                    handler=handler,
                    headers=info.request.headers,
                    cookies=info.request.cookies,
                    logged_in=bool(v and v.user_key),
                )
            except Exception:
                logger.exception("Failed to count a page view")

    return instrumentation


REDIRECT_STATUSES = {"301", "302", "303", "307", "308"}


def response_type(status: str, content_type: str) -> Literal["redirect", "html", "json", "other"]:
    """What the response was, by its status and ``Content-Type``: ``redirect``, ``html``, ``json`` or ``other``.
    Redirects go by status, since web.py's carry ``text/html`` too."""
    if status in REDIRECT_STATUSES:
        return "redirect"
    content_type = content_type.lower()
    if content_type.startswith("text/html"):
        return "html"
    if "json" in content_type:
        return "json"
    return "other"


def backend(name: str) -> str | None:
    """The backend service a timing is for: ``infobase``, ``memcache``, ``db``, ``solr`` or ``ia``; None if it isn't one.

    ``name`` is a web.py infogami stat (``memcache.get``, ``infobase``, ``db``) or a Server-Timing metric
    (``solr``, ``db-legacy``, ``ia-loans``). ``archive.org`` is None: ``ia.get_api_response`` times its
    request as ``ia-metadata`` too. So is ``db-checkout``, waiting for a pool connection, which isn't a query.

    >>> backend("memcache.get_multi"), backend("db-legacy"), backend("ia-loans"), backend("render-jinja")
    ('memcache', 'db', 'ia', None)
    """
    name = name.split(".", maxsplit=1)[0]
    if name in ("infobase", "memcache", "solr", "db"):
        return name
    if name == "db-legacy":
        return "db"
    if name == "ia" or name.startswith("ia-"):
        return "ia"
    return None


def record_backend_times(server: Literal["fastapi", "webpy"], timings: Iterable[tuple[str, int, float]]) -> None:
    """Record one request's time in each backend it called, from its ``(name, calls, seconds)`` timings."""
    calls_by_backend: dict[str, int] = {}
    seconds_by_backend: dict[str, float] = {}
    for name, calls, seconds in timings:
        if service := backend(name):
            calls_by_backend[service] = calls_by_backend.get(service, 0) + calls
            seconds_by_backend[service] = seconds_by_backend.get(service, 0.0) + seconds
    for service, seconds in seconds_by_backend.items():
        BACKEND_SECONDS.labels(server, service).observe(seconds)
        BACKEND_CALLS.labels(server, service).inc(calls_by_backend[service])


def webpy_backend_times(timings: server_timing.RequestTimings) -> list[tuple[str, int, float]]:
    """A web.py request's timings: infogami's stats (infobase, memcache, legacy DB) in ``web.ctx.stats``,
    and the Server-Timing ones (Solr, the async DB pool, archive.org), which record into ``timings``."""
    stats = [(s.name, 1, s.time) for s in web.ctx.get("stats", [])]
    return stats + [(name, calls, seconds) for name, (calls, seconds, _) in timings.snapshot().items()]


@functools.cache
def _fastapi_app() -> FastAPI | None:
    """The FastAPI routes, for naming web.py requests the way FastAPI would."""
    from fastapi import FastAPI  # noqa: PLC0415

    from openlibrary.asgi_app import _include_routers  # noqa: PLC0415

    app = FastAPI()
    try:
        _include_routers(app)
    except Exception:
        logger.exception("Failed to load the FastAPI routes; naming web.py requests by their infogami routes only")
        return None
    return app


def fastapi_route_name(method: str, path: str) -> str | None:
    """The handler label FastAPI's instrumentator gives this request, or None if no FastAPI route serves it."""
    if (app := _fastapi_app()) is None:
        return None
    scope = {"type": "http", "method": method, "path": path, "root_path": "", "headers": [], "app": app}
    return routing.get_route_name(Request(scope), should_include_root_path=False)


class _Unsupported(Exception):
    pass


_CATEGORIES = {
    sre.CATEGORY_DIGIT: r"\d",
    sre.CATEGORY_NOT_DIGIT: r"\D",
    sre.CATEGORY_SPACE: r"\s",
    sre.CATEGORY_NOT_SPACE: r"\S",
    sre.CATEGORY_WORD: r"\w",
    sre.CATEGORY_NOT_WORD: r"\W",
}
_VARIABLE_OPS = (sre.IN, sre.ANY, sre.NOT_LITERAL)
_OLID_PARAMS = {"W": "work_id", "M": "edition_id", "A": "author_id", "T": "tag_id"}
_OLID = re.compile(r"OL\d+[AMWLT]")


def _char_class(items) -> tuple[str, bool]:
    """A regex for an ``IN`` node, and whether it can match ``/``."""
    negate = items[0][0] is sre.NEGATE
    parts = []
    slash = False
    for op, av in items[1:] if negate else items:
        if op is sre.LITERAL:
            parts.append(re.escape(chr(av)))
            slash |= av == ord("/")
        elif op is sre.RANGE:
            parts.append(f"{re.escape(chr(av[0]))}-{re.escape(chr(av[1]))}")
            slash |= av[0] <= ord("/") <= av[1]
        elif op is sre.CATEGORY and av in _CATEGORIES:
            parts.append(_CATEGORIES[av])
            slash |= av in (sre.CATEGORY_NOT_DIGIT, sre.CATEGORY_NOT_SPACE, sre.CATEGORY_NOT_WORD)
        else:
            raise _Unsupported(op)
    return f"[{'^' if negate else ''}{''.join(parts)}]", slash != negate


def _variable(op, av) -> tuple[str, bool]:
    if op is sre.ANY:
        return ".", True
    if op is sre.NOT_LITERAL:
        return f"[^{re.escape(chr(av))}]", av != ord("/")
    return _char_class(av)


def _instrument(items, params: list[bool]) -> str:
    """Rewrite a parsed regex, capturing each variable part (``\\d+``, ``[^/]+``, ``.*``) as ``p<n>``.
    Literals, including the alternative of a ``(lists|series)`` that matched, are kept as they are."""
    out = []
    for op, av in items:
        if op is sre.LITERAL:
            out.append(re.escape(chr(av)))
        elif op is sre.SUBPATTERN:
            out.append(f"(?:{_instrument(av[-1], params)})")
        elif op is sre.BRANCH:
            out.append(f"(?:{'|'.join(_instrument(branch, params) for branch in av[1])})")
        elif op is sre.AT and av in (sre.AT_BEGINNING, sre.AT_END, sre.AT_BEGINNING_STRING, sre.AT_END_STRING):
            pass
        elif op in (sre.MAX_REPEAT, sre.MIN_REPEAT):
            low, high, sub = av
            quantifier = f"{{{low},{'' if high is sre.MAXREPEAT else high}}}" + ("?" if op is sre.MIN_REPEAT else "")
            if len(sub) == 1 and sub[0][0] in _VARIABLE_OPS:
                regex, slash = _variable(*sub[0])
                out.append(f"(?P<p{len(params)}>{regex}{quantifier})")
                params.append(slash)
            else:
                out.append(f"(?:{_instrument(sub, params)}){quantifier}")
        elif op is sre.ANY:  # an unescaped dot, as in /sw.js: one character, not a parameter
            out.append(".")
        elif op in _VARIABLE_OPS:
            regex, slash = _variable(op, av)
            out.append(f"(?P<p{len(params)}>{regex})")
            params.append(slash)
        else:
            raise _Unsupported(op)
    return "".join(out)


@functools.cache
def _instrumented(pattern: str) -> tuple[re.Pattern[str], tuple[bool, ...]] | None:
    params: list[bool] = []
    try:
        return re.compile(_instrument(sre_parse.parse(pattern), params)), tuple(params)
    except _Unsupported, re.error:
        return None


def _param_name(before: str, after: str, can_contain_slash: bool) -> str:
    if before.endswith("OL") and after[:1] in _OLID_PARAMS:
        return _OLID_PARAMS[after[:1]]
    if before.endswith("/OL") and after[:1] == "L":
        return "list_id"
    if before.endswith("/people/"):
        return "username"
    return "key:path" if can_contain_slash else "key"


def route_template(pattern: str, path: str) -> str:
    """The FastAPI-style template for the infogami route ``pattern``, as it matched ``path``.

    >>> route_template(r"/works/OL(\\d+)W/notes", "/works/OL1W/notes")
    '/works/OL{work_id}W/notes'
    >>> route_template(r"((?:/people/[^/]+)?/(?:lists|series)/OL\\d+L)/editions", "/people/foo/lists/OL1L/editions")
    '/people/{username}/lists/{list_id}/editions'
    """
    if not (instrumented := _instrumented(pattern)) or not (match := instrumented[0].fullmatch(path)):
        return pattern  # still one label per route
    template = ""
    end = 0
    names: set[str] = set()
    spans: list[list] = []
    for i, can_contain_slash in enumerate(instrumented[1]):
        start, stop = match.span(f"p{i}")
        if start == stop:  # unmatched or empty
            continue
        if spans and spans[-1][1] == start:  # adjacent, like the digits of a year: one parameter
            spans[-1][1:] = stop, spans[-1][2] or can_contain_slash
        else:
            spans.append([start, stop, can_contain_slash])
    for start, stop, can_contain_slash in spans:
        if start < end:  # inside a part already replaced
            continue
        if _OLID.fullmatch(path, start, stop):  # e.g. a [^/]+ that matched OL1W: name it as if the route said OL\d+W
            start, stop = start + 2, stop - 1
        template += path[end:start]
        name = _param_name(template, path[stop:], can_contain_slash)
        if name == "list_id":  # the whole OL1L, as the FastAPI list routes take it
            template = template.removesuffix("OL")
            stop += 1
        name, _, converter = name.partition(":")
        unique, n = name, 2
        while unique in names:  # FastAPI needs distinct names
            unique, n = f"{name}{n}", n + 1
        names.add(unique)
        template += f"{{{unique}{':' if converter else ''}{converter}}}"
        end = stop
    return template + path[end:]


_OLID_KEY = re.compile(r"/(\w+)/OL\d+([AMWLT])(/[^/]+)?")


def _key_template(key: str) -> str:
    """e.g. ``/books/OL1M`` -> ``/books/OL{edition_id}M``, for pages infogami serves by type.
    A title still in the path (``ReadableUrlProcessor`` redirected before taking it out) becomes ``/{title}``."""
    if m := _OLID_KEY.fullmatch(key):
        return route_template(rf"/{m[1]}/OL\d+{m[2]}", key.removesuffix(m[3] or "")) + ("/{title}" if m[3] else "")
    if re.fullmatch(r"/people/[^/]+", key):  # users have no type pattern
        return "/people/{username}"
    for pattern in types.type_patterns:
        if pattern.startswith("^") and re.search(pattern, key):
            return route_template(pattern, key)
    return "/{key:path}"


def _with_title(template: str, real_path: str, requested_path: str) -> str:
    """Put back the ``/{title}`` segment ``ReadableUrlProcessor`` took out of the path."""
    real, requested, segments = real_path.split("/"), requested_path.split("/"), template.split("/")
    if len(requested) != len(real) + 1 or len(segments) != len(real):
        return template
    for i in range(1, len(requested)):
        if requested[:i] == real[:i] and requested[i + 1 :] == real[i:]:
            return "/".join([*segments[:i], "{title}", *segments[i:]])
    return template


def infogami_route_name(route: InfogamiRoute, requested_path: str) -> str:
    """The infogami ``route`` as a FastAPI template. ``requested_path`` is the path before processors rewrote it."""
    path = route.path
    suffix = ""
    if route.encoding and path.endswith(f".{route.encoding}"):
        suffix = f".{route.encoding}"
        path = path.removesuffix(suffix)

    if route.route in infogami_app.pages:
        template = route_template(route.route, path)
    elif (parts := path.rpartition("/"))[0] and parts[2] in infogami_app.views:
        # infogami finds a view's page type by fetching the page, so go by the path instead
        template = f"{_key_template(parts[0])}/{parts[2]}"
    else:  # a page infogami serves by its type
        template = _key_template(path)
    mode = "" if route.mode == "view" else f"?m={route.mode}"
    return _with_title(template, path, requested_path.removesuffix(suffix)) + suffix + mode


def capture_infogami_route() -> None:
    """web.py load hook finding the route just before the handler runs, as some handlers (e.g. /addbook) change the path.
    Add it innermost, after processors like ReadableUrlProcessor that rewrite the path."""
    try:
        web.ctx.infogami_route = find_infogami_route()
    except web.HTTPError:  # unknown encoding; the request fails with a 406
        pass
    except Exception:
        logger.exception("Failed to find the infogami route for request metrics")


def webpy_route_name(requested_path: str) -> str:
    if name := fastapi_route_name(web.ctx.method, requested_path):
        return name
    # Requests that ended before capture_infogami_route() ran, e.g. a ReadableUrlProcessor redirect, are looked up now
    try:
        route = web.ctx.get("infogami_route") or find_infogami_route()
    except web.HTTPError:  # unknown encoding
        return "none"
    return infogami_route_name(route, requested_path)


class WebPyPrometheusProcessor:
    """web.py processor recording FastAPI's request metrics. Add it outermost, so it times the other processors too."""

    def __init__(self, instrumentation: Callable[[metrics.Info], None]) -> None:
        self.instrumentation = instrumentation

    def __call__(self, handler):
        requested_path = web.ctx.path  # before e.g. ReadableUrlProcessor rewrites it
        # Before the handler too: rendering a page can replace web.ctx.env
        request = _request_scope(requested_path)
        visitor.set(None)  # so a request that ends before setup_contextvars, like a redirect, doesn't reuse the previous request's
        # Collects the timings of the code that records Server-Timing in FastAPI, e.g. Solr calls
        timings, token = server_timing.start_request()
        start = default_timer()
        body = None
        try:
            body = handler()
            return body
        finally:
            duration = max(default_timer() - start, 0.0)
            server_timing.end_request(token)
            try:
                self._record(requested_path, request, body, duration, timings)
            except Exception:
                logger.exception("Failed to record Prometheus request metrics")

    def _record(self, requested_path: str, request: dict, body, duration: float, timings: server_timing.RequestTimings) -> None:
        handler = webpy_route_name(requested_path)
        if any(re.search(pattern, handler) for pattern in EXCLUDED_HANDLERS):
            return

        status = web.ctx.status.split(" ", maxsplit=1)[0]
        response = Response(status_code=int(status))
        response.headers["content-length"] = str(_response_size(body))
        if content_type := _response_header("Content-Type"):
            response.headers["content-type"] = content_type
        self.instrumentation(
            metrics.Info(
                request=Request(request),
                response=response,
                method=web.ctx.method,
                modified_handler=handler,
                modified_status=status,
                modified_duration=duration,
                modified_duration_without_streaming=duration,
            )
        )
        record_backend_times("webpy", webpy_backend_times(timings))


def _request_scope(path: str) -> dict:
    """The current web.py request as an ASGI scope, for the instrumentation's ``Request``."""
    env = web.ctx.env
    headers = [(name[5:].replace("_", "-").lower().encode("latin-1"), value.encode("latin-1", "replace")) for name, value in env.items() if name[:5] == "HTTP_"]
    if env.get("CONTENT_LENGTH"):
        headers.append((b"content-length", env["CONTENT_LENGTH"].encode()))
    return {"type": "http", "method": web.ctx.method, "path": path, "query_string": env.get("QUERY_STRING", "").encode("latin-1", "replace"), "headers": headers}


def _response_header(name: str) -> str | None:
    return next((value for key, value in web.ctx.get("headers", []) if key.lower() == name.lower()), None)


def _response_size(body) -> int:
    if (length := _response_header("Content-Length")) is not None:
        return int(length)
    if isinstance(body, str):
        return len(body.encode())
    if isinstance(body, bytes):
        return len(body)
    return 0  # streamed


def instrument_webpy(app: web.application, wsgi_app):
    """Record request metrics for the web.py ``app``, and serve them at ``/metrics`` from ``wsgi_app``.

    Only call this in the web.py server: FastAPI loads the web.py app too, and records its own metrics.
    """
    if instrumentation := request_metrics("webpy"):
        app.processors.insert(0, WebPyPrometheusProcessor(instrumentation))
        app.add_processor(web.loadhook(capture_infogami_route))
        _fastapi_app()  # load the routes now, not in the first request

    metrics_app = make_wsgi_app(metrics_registry())

    def wrapper(environ, start_response):
        if environ.get("PATH_INFO") == "/metrics":
            return metrics_app(environ, start_response)
        return wsgi_app(environ, start_response)

    return wrapper
