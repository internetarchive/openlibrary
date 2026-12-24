"""Prometheus metrics for how close FastAPI is to saturation, for sizing and autoscaling.

* ``ol_event_loop_lag_seconds``: how late the event loop wakes a task that asked for a 0.1s sleep.
  Anything blocking the loop (sync calls in ``async def`` handlers, e.g. Valkey) shows up here.
* ``ol_gc_pause_seconds``: how long each garbage collection stopped the process. Generation 2 is a full collection.
* ``ol_http_requests_in_flight``: requests being handled right now.
* ``ol_threadpool_in_use``: threads busy in anyio's default thread pool, which runs FastAPI's sync handlers.
* ``ol_async_db_pool_*``: the async DB pool's connections and the requests waiting for one.
* ``ol_http_client_pool_*``: each outgoing HTTP client's pooled connections by state, and the requests waiting for one
  (see ``server_timing.pool_stats``). Connections stuck in ``connecting`` are leaked pool slots.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
from collections import deque
from timeit import default_timer
from typing import TYPE_CHECKING

import anyio.to_thread
from prometheus_client import Gauge, Histogram

from openlibrary.core import async_db
from openlibrary.utils import server_timing

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Receive, Scope, Send

SAMPLE_INTERVAL = 0.1  # seconds
# Lag is normally under a millisecond; the upper buckets catch a blocked loop
LAG_BUCKETS = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5)

EVENT_LOOP_LAG = Histogram("ol_event_loop_lag_seconds", "How much later than requested the event loop woke a task.", buckets=LAG_BUCKETS)
GC_PAUSE = Histogram("ol_gc_pause_seconds", "How long a garbage collection stopped the process.", ("generation",), buckets=LAG_BUCKETS)
# "livesum": in multiprocess mode, the sum over live workers (prometheus_multiprocess deletes dead workers' files)
IN_FLIGHT = Gauge("ol_http_requests_in_flight", "Requests being handled right now.", multiprocess_mode="livesum")
THREADPOOL_IN_USE = Gauge("ol_threadpool_in_use", "Threads busy in anyio's default thread pool.", multiprocess_mode="livesum")
DB_POOL_REQUESTS_WAITING = Gauge("ol_async_db_pool_requests_waiting", "Requests waiting for an async DB pool connection.", multiprocess_mode="livesum")
DB_POOL_SIZE = Gauge("ol_async_db_pool_size", "Connections currently in the async DB pool.", multiprocess_mode="livesum")
DB_POOL_AVAILABLE = Gauge("ol_async_db_pool_available", "Idle connections in the async DB pool.", multiprocess_mode="livesum")
HTTP_POOL_CONNECTIONS = Gauge(
    "ol_http_client_pool_connections",
    "Connections in an outgoing HTTP client's pool, by state (connecting, active, idle). client is the timing name, e.g. ia.",
    ("client", "state"),
    multiprocess_mode="livesum",
)
HTTP_POOL_WAITING = Gauge(
    "ol_http_client_pool_requests_waiting",
    "Requests waiting for a connection in an outgoing HTTP client's pool.",
    ("client",),
    multiprocess_mode="livesum",
)


_gc_started = 0.0
_gc_pauses: deque[tuple[int, float]] = deque()


def _time_gc(phase: str, info: dict[str, int]) -> None:
    """A ``gc.callbacks`` entry. It only queues the pause: a collection can start while prometheus_client holds its
    lock, so observing the histogram here could deadlock."""
    global _gc_started
    if phase == "start":
        _gc_started = default_timer()
    else:
        _gc_pauses.append((info["generation"], default_timer() - _gc_started))


def record_gc_pauses() -> None:
    while _gc_pauses:
        generation, seconds = _gc_pauses.popleft()
        GC_PAUSE.labels(generation).observe(seconds)


class InFlightMiddleware:
    """ASGI middleware counting the HTTP requests in flight, until their responses are sent."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        with IN_FLIGHT.track_inprogress():
            await self.app(scope, receive, send)


def sample_pools() -> None:
    """Record the thread pool, DB pool and HTTP client pool gauges."""
    THREADPOOL_IN_USE.set(anyio.to_thread.current_default_thread_limiter().borrowed_tokens)
    if stats := async_db.pool_stats():
        DB_POOL_REQUESTS_WAITING.set(stats["requests_waiting"])
        DB_POOL_SIZE.set(stats["pool_size"])
        DB_POOL_AVAILABLE.set(stats["pool_available"])
    for client, counts in server_timing.pool_stats().items():
        for state in server_timing.POOL_STATES:
            HTTP_POOL_CONNECTIONS.labels(client, state).set(counts[state])
        HTTP_POOL_WAITING.labels(client).set(counts["waiting"])


async def _sample_forever() -> None:
    while True:
        start = default_timer()
        await asyncio.sleep(SAMPLE_INTERVAL)
        EVENT_LOOP_LAG.observe(max(default_timer() - start - SAMPLE_INTERVAL, 0.0))
        sample_pools()
        record_gc_pauses()


@contextlib.asynccontextmanager
async def sampling():
    """Measure the event loop lag and garbage collections, and sample the pools, every ``SAMPLE_INTERVAL`` during the
    block. For FastAPI's lifespan."""
    gc.callbacks.append(_time_gc)
    task = asyncio.create_task(_sample_forever(), name="saturation-metrics")
    try:
        yield
    finally:
        gc.callbacks.remove(_time_gc)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
