"""Per-request backend timings for the ``Server-Timing`` response header (FastAPI only).

https://www.w3.org/TR/server-timing/ -- shown in the browser devtools Network tab.

web.py collects them too, without the header, for the ``ol_request_backend_seconds``
Prometheus metric (see ``openlibrary.utils.prometheus.WebPyPrometheusProcessor``).

Timings live in a ContextVar, which FastAPI's threadpool and ``async_bridge`` copy,
so sync code called from a request records into the same place. Outside a request
everything here is a no-op, except that each HTTP call and ``timed()`` block is still
observed in the ``ol_backend_call_seconds`` Prometheus histogram.

Metric names are used as given, so keep them HTTP tokens and avoid ``total``,
``sentry-trace`` and ``baggage`` (Sentry's browser SDK reads those two). Each name is also
the ``call`` label of ``ol_backend_call_seconds``, so it must be a fixed name for a service or
endpoint (``ia-metadata``, ``solr``), never built from a host, URL or ID: every new name adds series.
"""

from __future__ import annotations

import asyncio
import threading
import time
import weakref
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

import httpx2
import redis.exceptions
import requests
import web
from prometheus_client import Counter, Histogram

from infogami.utils import stats
from openlibrary.utils.async_utils import AsyncBridge, async_bridge

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

# Up to the longest timeouts we set (30s), with 3s, archive.org metadata's timeout, as a bound.
CALL_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 10, 30, 60)
CALL_SECONDS = Histogram(
    "ol_backend_call_seconds",
    "Time of each call to a backend: an HTTP request until its body is read, or a timed() block. "
    "server is fastapi or webpy; call is the timing name, e.g. ia-metadata or solr; outcome is ok, error (a 5xx or an exception), timeout, "
    "or pool_timeout (no free connection in our own HTTP client's pool, so the backend was never asked).",
    ("server", "call", "outcome"),
    buckets=CALL_BUCKETS,
)
IA_AVAILABILITY_SERVICE_ERRORS = Counter(
    "ol_ia_availability_service_errors_total",
    "archive.org availability API answers that reported an error. ol_backend_call_seconds counts these calls as ok.",
)
# fastapi or webpy, set by openlibrary.utils.prometheus.request_metrics; other in scripts.
_server = "other"


def set_server(server: str) -> None:
    global _server
    _server = server


_TIMEOUTS = (httpx2.TimeoutException, requests.Timeout, TimeoutError, redis.exceptions.TimeoutError)


def _timeout(error: BaseException) -> str | None:
    """The outcome for a timeout: pool_timeout if our client had no free connection, timeout for any other, None if not one."""
    if isinstance(error, httpx2.PoolTimeout):
        return "pool_timeout"
    return "timeout" if isinstance(error, _TIMEOUTS) else None


def _outcome(failed: bool, timeout: str | None) -> str:
    return timeout or ("error" if failed else "ok")


class RequestTimings:
    """(count, seconds, failures) per metric name, for one request. Thread-safe."""

    def __init__(self) -> None:
        self.start = time.perf_counter()
        self._lock = threading.Lock()
        self._metrics: dict[str, list[float]] = {}
        self._open: dict[int, list[tuple[str | None, float]]] = {}  # infogami stats.begin() calls, per thread
        self._blocking: dict[str, list[float]] = {}  # source -> [count, seconds]
        # Sync calls in progress, per thread: (source, started, counts toward blocking).
        # Per request, so a begin() whose end() never ran can't leak into later requests.
        self._sync: dict[int, list[tuple[str | None, float, bool]]] = {}

    def _sync_start(self, source: str | None) -> None:
        with self._lock:
            stack = self._sync.setdefault(threading.get_ident(), [])
            # Only the outermost named call counts, so an infobase read's own SQL isn't counted twice.
            counts = source is not None and not any(s[0] for s in stack) and _on_event_loop()
            stack.append((source, time.perf_counter(), counts))

    def _sync_end(self) -> None:
        with self._lock:
            if not (stack := self._sync.get(threading.get_ident())):
                return
            source, started, counts = stack.pop()
        if counts and source is not None:
            self.record_blocking(source, time.perf_counter() - started)

    def record_blocking(self, source: str, seconds: float) -> None:
        """Sync I/O that held the event loop: counts toward ``blocking``, broken down by source."""
        self.record("blocking", seconds)
        with self._lock:
            entry = self._blocking.setdefault(source, [0, 0.0])
            entry[0] += 1
            entry[1] += seconds

    def blocking_breakdown(self) -> list[tuple[str, int, float]]:
        with self._lock:
            return sorted(((source, int(count), seconds) for source, (count, seconds) in self._blocking.items()), key=lambda b: -b[2])

    def record(self, name: str, seconds: float, failed: bool = False, count: int = 1) -> None:
        with self._lock:
            metric = self._metrics.setdefault(name, [0, 0.0, 0])
            metric[0] += count
            metric[1] += seconds
            metric[2] += failed

    def snapshot(self) -> dict[str, tuple[int, float, int]]:
        with self._lock:
            return {name: (int(count), seconds, int(failures)) for name, (count, seconds, failures) in self._metrics.items()}

    def _begin(self, name: str | None) -> None:
        with self._lock:
            self._open.setdefault(threading.get_ident(), []).append((name, time.perf_counter()))

    def _inside(self, name: str) -> bool:
        with self._lock:
            return any(open_name == name for open_name, _ in self._open.get(threading.get_ident(), ()))

    def _end(self) -> tuple[str, float] | None:
        """Close the innermost ``_begin()``; its name and seconds, if it was named."""
        with self._lock:
            if not (stack := self._open.get(threading.get_ident())):
                return None
            name, started = stack.pop()
        if name is None:
            return None
        seconds = time.perf_counter() - started
        self.record(name, seconds)
        return name, seconds


_current: ContextVar[RequestTimings | None] = ContextVar("server_timing", default=None)
_rendering: ContextVar[_Render | None] = ContextVar("server_timing_rendering", default=None)


def start_request() -> tuple[RequestTimings, object]:
    timings = RequestTimings()
    return timings, _current.set(timings)


def end_request(token) -> None:
    _current.reset(token)


class Call:
    """Set ``failed`` for errors that don't raise, e.g. a 5xx response."""

    failed = False
    timeout: str | None = None


@contextmanager
def timed(name: str) -> Iterator[Call]:
    """Time the block (sync or async) as ``name``; it counts as failed if it raises, and as timed out if that's a timeout."""
    call = Call()
    started = time.perf_counter()
    try:
        yield call
    except Exception as e:  # not BaseException: a cancelled request isn't a backend failure
        call.failed = True
        # cashews wraps a Redis error in CacheBackendInteractionError.
        call.timeout = next((t for err in (e, e.__cause__) if err is not None and (t := _timeout(err))), None)
        raise
    finally:
        seconds = time.perf_counter() - started
        if (timings := _current.get()) is not None:
            timings.record(name, seconds, call.failed)
        CALL_SECONDS.labels(_server, name, _outcome(call.failed, call.timeout)).observe(seconds)


class _HttpCall:
    """One request's timing, recorded once: when its response body is closed, or on error."""

    def __init__(self, timings: RequestTimings | None, name: str) -> None:
        self.timings = timings
        self.name = name
        self.started = time.perf_counter()
        self.failed = False
        self.timeout: str | None = None
        self._recorded = False

    @classmethod
    def start(cls, request: httpx2.Request, default_name: str) -> _HttpCall:
        return cls(_current.get(), request.extensions.get("server_timing", default_name))

    def fail(self, error: Exception) -> None:
        self.failed = True
        self.timeout = self.timeout or _timeout(error)

    def finish(self) -> None:
        if not self._recorded:
            self._recorded = True
            seconds = time.perf_counter() - self.started
            if self.timings is not None:
                self.timings.record(self.name, seconds, self.failed)
            CALL_SECONDS.labels(_server, self.name, _outcome(self.failed, self.timeout)).observe(seconds)

    def got_response(self, response: httpx2.Response) -> bool:
        """Note the response; True if its body is still to be read, so needs wrapping."""
        self.failed = response.is_server_error
        if response.is_closed:  # body was already in memory, e.g. from httpx2.MockTransport
            self.finish()
            return False
        return True


class TimedTransport(httpx2.AsyncBaseTransport):
    """Times every request an ``httpx2.AsyncClient`` sends, e.g.
    ``httpx2.AsyncClient(transport=TimedTransport("solr"))``. That client ignores the
    proxy environment variables; for one that must keep them, use ``timed_async_client``.

    Requests are timed as ``name`` unless they name themselves, e.g.
    ``client.get(url, extensions={"server_timing": "ia-loans"})``.

    Each timing runs until the response body is closed, so it includes the download;
    httpx2 reads the body only after the transport returns. A response streamed with
    ``stream=True`` and never closed isn't recorded. 5xx responses and transport
    errors (timeouts, refused connections) count as failed; each redirect is its own call.
    """

    def __init__(self, name: str, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self.name = name
        self._transport = transport or httpx2.AsyncHTTPTransport()
        _transports.add(self)

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        call = _HttpCall.start(request, self.name)
        try:
            response = await self._transport.handle_async_request(request)
        except Exception as e:
            call.fail(e)
            call.finish()
            raise
        if call.got_response(response):
            assert isinstance(response.stream, httpx2.AsyncByteStream)
            response.stream = _TimedAsyncStream(response.stream, call)
        return response

    async def aclose(self) -> None:
        await self._transport.aclose()


class TimedSyncTransport(httpx2.BaseTransport):
    """``TimedTransport`` for a sync ``httpx2.Client``."""

    def __init__(self, name: str, transport: httpx2.BaseTransport | None = None) -> None:
        self.name = name
        self._transport = transport or httpx2.HTTPTransport()
        _transports.add(self)

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        call = _HttpCall.start(request, self.name)
        try:
            with _blocking(self.name):
                response = self._transport.handle_request(request)
        except Exception as e:
            call.fail(e)
            call.finish()
            raise
        if call.got_response(response):
            assert isinstance(response.stream, httpx2.SyncByteStream)
            response.stream = _TimedSyncStream(response.stream, call)
        return response

    def close(self) -> None:
        self._transport.close()


_transports: weakref.WeakSet[TimedTransport | TimedSyncTransport] = weakref.WeakSet()
POOL_STATES = ("connecting", "active", "idle")


def pool_stats() -> dict[str, dict[str, int]]:
    """Each timed client's pooled connections by state (``POOL_STATES``) and its requests ``waiting`` for one, summed by name.

    A connection stays ``connecting`` only for its handshake, so a ``connecting`` count that keeps rising means connections
    are stuck holding pool slots; once all slots are taken every call fails with ``httpx2.PoolTimeout``.
    """
    stats: dict[str, dict[str, int]] = {}
    for transport in list(_transports):
        # httpx2's own transports keep their httpcore2 pool in _pool; others (e.g. httpx2.MockTransport) have none.
        if (pool := getattr(transport._transport, "_pool", None)) is None:
            continue
        counts = stats.setdefault(transport.name, dict.fromkeys((*POOL_STATES, "waiting"), 0))
        for connection in list(pool.connections):
            if connection.is_idle():
                counts["idle"] += 1
            else:
                counts["connecting" if connection.info() == "CONNECTING" else "active"] += 1
        counts["waiting"] += sum(1 for request in list(pool._requests) if request.is_queued())
    return stats


def timed_async_client(name: str, **kwargs) -> httpx2.AsyncClient:
    """An ``httpx2.AsyncClient(**kwargs)`` whose requests are timed as ``name``.

    Unlike ``AsyncClient(transport=TimedTransport(name))``, it keeps ``HTTP(S)_PROXY`` and
    ``NO_PROXY`` from the environment: httpx2 drops them when given a transport, so calls to
    hosts that are only reachable through the proxy (e.g. BetterWorldBooks) would hang.
    """
    return _time_transports(name, httpx2.AsyncClient(**kwargs))


# Separate from timed_async_client so no line assigns httpx2.AsyncClient(), which the no-bare-httpx-async-client hook rejects.
def _time_transports(name: str, client: httpx2.AsyncClient) -> httpx2.AsyncClient:
    client._transport = TimedTransport(name, client._transport)
    client._mounts = {pattern: transport and TimedTransport(name, transport) for pattern, transport in client._mounts.items()}
    return client


class _TimedAsyncStream(httpx2.AsyncByteStream):
    def __init__(self, stream: httpx2.AsyncByteStream, call: _HttpCall) -> None:
        self._stream = stream
        self._call = call

    async def __aiter__(self) -> AsyncIterator[bytes]:
        try:
            async for chunk in self._stream:
                yield chunk
        except Exception as e:
            self._call.fail(e)
            raise

    async def aclose(self) -> None:
        try:
            await self._stream.aclose()
        finally:
            self._call.finish()


class _TimedSyncStream(httpx2.SyncByteStream):
    def __init__(self, stream: httpx2.SyncByteStream, call: _HttpCall) -> None:
        self._stream = stream
        self._call = call

    def __iter__(self) -> Iterator[bytes]:
        try:
            yield from self._stream
        except Exception as e:
            self._call.fail(e)
            raise

    def close(self) -> None:
        try:
            self._stream.close()
        finally:
            self._call.finish()


class _Render:
    """The template render in progress: its engine's metric name, and when it last (re)started."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.started = time.perf_counter()


@contextmanager
def timed_render(name: str) -> Iterator[None]:
    """Time template rendering as ``name``: ``render-jinja`` or ``render-templetor``.

    The engines nest in each other, so each records only its own time: rendering
    the other engine pauses the outer one's timer, and the two add up to the total
    render time. A render nested in the same engine counts once, in the outermost.

    Includes any Solr/DB/etc. calls the templates make, which also show under their own names.
    """
    outer = _rendering.get()
    if (timings := _current.get()) is None or (outer is not None and outer.name == name):
        yield
        return
    render = _Render(name)
    if outer is not None:  # pause the other engine
        timings.record(outer.name, render.started - outer.started, count=0)
    token = _rendering.set(render)
    failed = False
    try:
        yield
    except Exception:
        failed = True
        raise
    finally:
        _rendering.reset(token)
        ended = time.perf_counter()
        timings.record(name, ended - render.started, failed)
        if outer is not None:  # resume it
            outer.started = ended


def format_header(timings: RequestTimings) -> str:
    """e.g. ``total;dur=294.1, solr;dur=57.0;desc="2 calls (1 failed)"``"""
    parts = [f"total;dur={(time.perf_counter() - timings.start) * 1000:.1f}"]
    for name, (count, seconds, failures) in sorted(timings.snapshot().items()):
        desc = f"{count} {'call' if count == 1 else 'calls'}" + (f" ({failures} failed)" if failures else "")
        if name == "blocking":
            desc = ", ".join(f"{source} {secs * 1000:.0f}ms ({n})" for source, n, secs in timings.blocking_breakdown())
        parts.append(f'{name};dur={seconds * 1000:.1f};desc="{desc}"')
    return ", ".join(parts)


def send_to_statsd(timings: RequestTimings) -> None:
    """Send the request's timings to Graphite, like web.py's X-OL-Stats hook does."""
    from openlibrary.core import stats as statsd  # noqa: PLC0415

    statsd.put("ol.fastapi.total", (time.perf_counter() - timings.start) * 1000)
    for name, (_, seconds, failures) in timings.snapshot().items():
        statsd.put(f"ol.fastapi.{name}", seconds * 1000)
        if failures:
            statsd.increment(f"ol.fastapi.{name}.failed", n=failures)
    for source, _, seconds in timings.blocking_breakdown():
        statsd.put(f"ol.fastapi.blocking.{source}", seconds * 1000)


def _infogami_metric_name(name: str) -> str | None:
    if name in ("db", "archive.org"):  # timed directly instead
        return None
    return name.split(".", maxsplit=1)[0]  # "infobase.get" -> "infobase"


_bridge_installed = False


def _on_event_loop() -> bool:
    """On a request's event loop (an async route), not in the threadpool or the bridge thread."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return threading.current_thread() is not async_bridge._thread


@contextmanager
def _blocking(source: str) -> Iterator[None]:
    """Count sync I/O that runs on the event loop toward ``blocking``."""
    if (timings := _current.get()) is None:
        yield
        return
    timings._sync_start(source)
    try:
        yield
    finally:
        timings._sync_end()


def install_legacy_bridge() -> None:
    """Time legacy code during FastAPI requests: infogami's ``stats.begin()/end()``
    (including Infobase), which would otherwise pile up in thread-local ``web.ctx``;
    every web.py DB query as ``db-legacy`` (except infobase's own in-process reads, which
    are part of ``infobase``; the async pool reports ``db``); and every Templetor template
    or macro render as ``render-templetor``, whichever helper called it.

    Sync I/O that runs on the event loop (an async route) also counts toward ``blocking``,
    broken down by source in its description: legacy DB, Infobase, sync HTTP,
    and ``async_bridge.run()`` waits. Only the outermost call counts, so nothing is
    counted twice; awaited I/O never counts.

    infobase calls are also observed in ``ol_backend_call_seconds``, always as ``ok``:
    infogami's ``end(error=True)`` is ignored, since in-process infobase reports ordinary
    not-founds that way."""
    global _bridge_installed
    if _bridge_installed:
        return
    original_begin, original_end = stats.begin, stats.end
    original_db_execute = web.db.DB._db_execute  # noqa: TID251
    original_template_call = web.template.Template.__call__

    original_bridge_run = AsyncBridge.run

    def begin(name, **kw):
        if (timings := _current.get()) is None:
            return original_begin(name, **kw)
        metric = _infogami_metric_name(name)
        timings._begin(metric)
        timings._sync_start(metric)

    def end(**kw):
        if (timings := _current.get()) is None:
            return original_end(**kw)
        if (ended := timings._end()) and ended[0] == "infobase":
            CALL_SECONDS.labels(_server, "infobase", "ok").observe(ended[1])
        timings._sync_end()

    def _db_execute(self, cur, sql_query):
        timings = _current.get()
        if timings is not None and timings._inside("infobase"):
            # Infobase's in-process reads (hybrid connection): already timed as infobase.
            return original_db_execute(self, cur, sql_query)
        with _blocking("db-legacy"), timed("db-legacy"):
            return original_db_execute(self, cur, sql_query)

    def bridge_run(self, coro):
        # Sync code on the event loop waiting for async_bridge (e.g. a bridged Solr query).
        with _blocking("bridge"):
            return original_bridge_run(self, coro)

    def template_call(self, *a, **kw):
        with timed_render("render-templetor"):
            return original_template_call(self, *a, **kw)

    stats.begin, stats.end = begin, end
    web.db.DB._db_execute = _db_execute  # noqa: TID251
    AsyncBridge.run = bridge_run  # type: ignore[method-assign]
    web.template.Template.__call__ = template_call
    _bridge_installed = True
