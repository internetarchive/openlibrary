import asyncio
import contextlib
import pathlib
import random
import re

import httpcore2
import httpx2
import pytest
import requests
import web
from prometheus_client import REGISTRY

from infogami.utils import stats
from openlibrary.core import vendors
from openlibrary.core.jinja import get_jinja_env
from openlibrary.plugins.upstream import lenny
from openlibrary.utils import server_timing
from openlibrary.utils.async_utils import async_bridge
from openlibrary.utils.solr import Solr

# https://www.w3.org/TR/server-timing/#the-server-timing-header-field
TOKEN = r"[A-Za-z0-9!#$%&'*+\-.^_`|~]+"
METRIC = re.compile(rf'^{TOKEN}(?:;{TOKEN}=(?:{TOKEN}|"(?:[^"\\]|\\.)*"))*$')


def parse(header: str) -> dict[str, dict[str, str]]:
    """Strictly parse a Server-Timing value into {name: {param: value}}."""
    metrics = {}
    for metric in header.split(", "):
        assert METRIC.match(metric), metric
        name, *params = metric.split(";")
        metrics[name] = dict(p.split("=", 1) for p in params)
    return metrics


@pytest.fixture
def timings():
    timings, token = server_timing.start_request()
    yield timings
    server_timing.end_request(token)


def test_timed_counts_calls_and_failures(timings):
    with server_timing.timed("solr"):
        pass
    with server_timing.timed("solr") as call:
        call.failed = True
    with pytest.raises(TimeoutError), server_timing.timed("solr"):
        raise TimeoutError
    with pytest.raises(asyncio.CancelledError), server_timing.timed("solr"):
        raise asyncio.CancelledError  # client went away; not a backend failure
    assert timings.snapshot()["solr"][::2] == (4, 2)
    assert parse(server_timing.format_header(timings))["solr"]["desc"] == '"4 calls (2 failed)"'


@pytest.mark.asyncio
async def test_solr_5xx_counts_as_failed(timings, httpx_mock):
    httpx_mock.add_response(status_code=503)
    await Solr("http://solr:8983/solr/openlibrary").raw_request("select", "q=*:*")
    assert timings.snapshot()["solr"][::2] == (1, 1)


class SlowBody(httpx2.AsyncByteStream):
    async def __aiter__(self):
        await asyncio.sleep(0.05)
        yield b"body"


class SyncBody(httpx2.SyncByteStream):
    def __iter__(self):
        yield b"body"


def timed_client(handler) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(transport=server_timing.TimedTransport("svc", httpx2.MockTransport(handler)))


@pytest.mark.asyncio
async def test_timed_transport_counts_5xx_and_errors_as_failed(timings):
    def handler(request):
        if request.url.path == "/down":
            raise httpx2.ConnectError("refused")
        return httpx2.Response(503 if request.url.path == "/5xx" else 200)

    async with timed_client(handler) as client:
        await client.get("http://svc/ok")
        await client.get("http://svc/5xx")
        with pytest.raises(httpx2.ConnectError):
            await client.get("http://svc/down")
    assert timings.snapshot()["svc"][::2] == (3, 2)


@pytest.mark.asyncio
async def test_timed_transport_includes_body_download(timings):
    async with timed_client(lambda request: httpx2.Response(200, stream=SlowBody())) as client:
        await client.get("http://svc/")
    count, seconds, _ = timings.snapshot()["svc"]
    assert count == 1
    assert seconds >= 0.05


def test_timed_sync_transport_with_per_call_names(timings):
    def handler(request):
        return httpx2.Response(503 if request.url.path == "/5xx" else 200, stream=SyncBody())

    with httpx2.Client(transport=server_timing.TimedSyncTransport("svc", httpx2.MockTransport(handler))) as client:
        with client.stream("GET", "http://svc/ok") as response:
            assert timings.snapshot() == {}  # still timing until the body is closed
            response.read()
        client.get("http://svc/5xx", extensions={"server_timing": "svc-other"})
    assert {name: (count, failures) for name, (count, _, failures) in timings.snapshot().items()} == {"svc": (1, 0), "svc-other": (1, 1)}


def test_nested_renders_count_once(timings):
    with server_timing.timed_render("render-jinja"), server_timing.timed_render("render-jinja"):
        pass
    with server_timing.timed_render("render-jinja"):
        pass
    assert timings.snapshot()["render-jinja"][0] == 2


def test_async_bridge_records_into_the_request(timings):
    async def query():
        with server_timing.timed("solr"):
            await asyncio.sleep(0)

    async_bridge.run(query())  # runs on async_bridge's own loop thread
    assert timings.snapshot()["solr"][0] == 1


def test_jinja_renders_are_timed(timings):
    get_jinja_env().from_string("{{ x }}").render(x=1)
    assert timings.snapshot()["render-jinja"][0] == 1


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def perf_counter(self) -> float:
        return self.now

    def tick(self, seconds: float) -> str:
        self.now += seconds
        return ""


class TestInfogamiBridge:
    @pytest.fixture(autouse=True)
    def bridge(self):
        server_timing.install_legacy_bridge()
        web.ctx.pop("stats", None)

    def test_records_during_request_without_touching_web_ctx(self, timings):
        stats.begin("infobase", key="k")
        stats.end(error=True)  # infogami errors (e.g. not-founds) aren't failures
        stats.end()  # unbalanced; ignored
        web.database(dbn="sqlite", db=":memory:").query("SELECT 1")
        assert {name: (count, failures) for name, (count, _, failures) in timings.snapshot().items()} == {"infobase": (1, 0), "db-legacy": (1, 0)}
        assert "stats" not in web.ctx

    def test_templetor_and_jinja_record_their_own_time(self, timings, monkeypatch):
        clock = FakeClock()
        monkeypatch.setattr(server_timing, "time", clock)
        templetor = web.template.Template("$def with (seconds, inner)\n$clock.tick(seconds)$:inner()\n", globals={"clock": clock})
        jinja = get_jinja_env().from_string("{{ clock.tick(5) }}{{ inner() }}")

        # Templetor (1s) -> Jinja (5s) -> Templetor (3s)
        templetor(1, lambda: jinja.render(clock=clock, inner=lambda: templetor(3, str)))

        snapshot = timings.snapshot()
        assert snapshot["render-templetor"] == (2, 4.0, 0)  # the nested one is a second call
        assert snapshot["render-jinja"] == (1, 5.0, 0)  # without the Templetor inside it

    def test_infobase_calls_are_observed(self, timings):
        before = call_count("infobase", "ok")
        stats.begin("infobase", path="/get")
        stats.end(error=True)
        assert call_count("infobase", "ok") - before == 1

    def test_unchanged_outside_request(self):
        stats.begin("infobase")
        stats.end()
        assert stats.stats_summary()["infobase"].count == 1
        web.ctx.pop("stats")


def test_all_metric_names_are_valid():
    root = pathlib.Path(__file__).parents[2]
    named = re.compile(r'server_timing\.(?:timed|timed_render|timed_async_client|Timed\w*Transport)\("([^"]*)"|"server_timing": "([^"]*)"')
    names = {a or b for path in root.rglob("*.py") if "tests" not in path.parts for a, b in named.findall(path.read_text())}
    names |= {"render-templetor", "db-legacy"} | {server_timing._infogami_metric_name(n) for n in ["infobase"]}
    assert {
        "solr",
        "db",
        "db-checkout",
        "db-legacy",
        "render-jinja",
        "render-templetor",
        "webpy-proxy",
        "valkey",
        "ia",
        "ia-loans",
        "ia-fts",
        "ia-metadata",
        "lenny-loans",
        "affiliate",
        "bwb",
        "coverstore-info",
    } <= names
    for name in names:
        assert re.fullmatch(TOKEN, name), name
        assert name not in {"total", "sentry-trace", "baggage"}, name


def call_count(call: str, outcome: str) -> float:
    return REGISTRY.get_sample_value("ol_backend_call_seconds_count", {"server": server_timing._server, "call": call, "outcome": outcome}) or 0


def test_each_http_call_is_observed_by_outcome(timings):
    def handler(request):
        if request.url.path == "/slow":
            raise httpx2.ReadTimeout("timed out", request=request)
        return httpx2.Response(503 if request.url.path == "/5xx" else 200)

    before = {outcome: call_count("svc-calls", outcome) for outcome in ("ok", "error", "timeout")}
    with httpx2.Client(transport=server_timing.TimedSyncTransport("svc-calls", httpx2.MockTransport(handler))) as client:
        client.get("http://svc/ok")
        client.get("http://svc/5xx")
        with pytest.raises(httpx2.ReadTimeout):
            client.get("http://svc/slow")
    assert {outcome: call_count("svc-calls", outcome) - n for outcome, n in before.items()} == {"ok": 1, "error": 1, "timeout": 1}


def test_pool_timeouts_are_told_apart_from_backend_timeouts(timings):
    def handler(request):
        raise httpx2.PoolTimeout("no free connection", request=request)

    before = {outcome: call_count("svc-pool", outcome) for outcome in ("timeout", "pool_timeout")}
    with httpx2.Client(transport=server_timing.TimedSyncTransport("svc-pool", httpx2.MockTransport(handler))) as client, pytest.raises(httpx2.PoolTimeout):
        client.get("http://svc/")
    with pytest.raises(httpx2.PoolTimeout), server_timing.timed("svc-pool"):
        raise httpx2.PoolTimeout("no free connection")
    assert {outcome: call_count("svc-pool", outcome) - n for outcome, n in before.items()} == {"timeout": 0, "pool_timeout": 2}


@pytest.mark.asyncio
async def test_pool_stats_counts_connections_by_state():
    started, release = asyncio.Event(), asyncio.Event()

    async def serve(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        started.set()
        await release.wait()
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        await writer.drain()
        await reader.read()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/"
    transport = server_timing.TimedTransport("svc-pool-stats")
    async with httpx2.AsyncClient(transport=transport) as client:
        request = asyncio.create_task(client.get(url))
        await started.wait()
        # A connection still being opened.
        transport._transport._pool._connections.append(httpcore2.AsyncHTTPConnection(origin=httpcore2.Origin(b"http", b"svc", 80)))
        assert server_timing.pool_stats()["svc-pool-stats"] == {"connecting": 1, "active": 1, "idle": 0, "waiting": 0}
        release.set()
        await request
        assert server_timing.pool_stats()["svc-pool-stats"] == {"connecting": 0, "active": 0, "idle": 1, "waiting": 0}
    server.close()


def test_pool_stats_skips_transports_without_a_pool():
    server_timing.TimedTransport("svc-mock", httpx2.MockTransport(lambda request: httpx2.Response(200)))
    assert "svc-mock" not in server_timing.pool_stats()


def test_calls_outside_a_request_are_observed():
    before = call_count("svc-background", "ok")
    with httpx2.Client(transport=server_timing.TimedSyncTransport("svc-background", httpx2.MockTransport(lambda request: httpx2.Response(200)))) as client:
        client.get("http://svc/")
    with server_timing.timed("svc-background"):
        pass
    assert call_count("svc-background", "ok") - before == 2


@pytest.mark.parametrize("error", [TimeoutError(), httpx2.ReadTimeout("timed out"), requests.ReadTimeout()])
def test_timed_block_that_times_out(timings, error):
    before = call_count("svc-timed", "timeout")
    with pytest.raises(type(error)), server_timing.timed("svc-timed"):
        raise error
    assert call_count("svc-timed", "timeout") - before == 1
    assert timings.snapshot()["svc-timed"][2] == 1


def test_calls_are_labelled_with_the_server(monkeypatch):
    monkeypatch.setattr(server_timing, "_server", "other")
    server_timing.set_server("webpy")
    with server_timing.timed("svc-server"):
        pass
    assert REGISTRY.get_sample_value("ol_backend_call_seconds_count", {"server": "webpy", "call": "svc-server", "outcome": "ok"}) == 1


@pytest.mark.asyncio
async def test_per_event_loop_clients_name_their_calls(timings, httpx_mock):
    httpx_mock.add_response(json={"loans": []})
    httpx_mock.add_response(status_code=503)
    await lenny.fetch_node_loans("http://lenny", "token", 1)
    await vendors._get_betterworldbooks_metadata("9780140328721")
    assert {name: (count, failures) for name, (count, _, failures) in timings.snapshot().items()} == {"lenny-loans": (1, 0), "bwb": (1, 1)}


def test_timed_async_client_keeps_the_environment_proxy(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    monkeypatch.setenv("NO_PROXY", "internal.example")
    client = server_timing.timed_async_client("svc")
    external = client._transport_for_url(httpx2.URL("https://bwb.example/"))
    internal = client._transport_for_url(httpx2.URL("https://internal.example/"))
    assert isinstance(external, server_timing.TimedTransport)
    assert isinstance(external._transport._pool, httpcore2.AsyncHTTPProxy)
    assert isinstance(internal, server_timing.TimedTransport)
    assert not isinstance(internal._transport._pool, httpcore2.AsyncHTTPProxy)


@pytest.mark.asyncio
async def test_pool_frees_connections_whose_request_gave_up_while_connecting():
    # httpcore 1.x leaves such connections in the pool for good, each holding a slot, until every call fails with PoolTimeout.
    rng = random.Random(3)

    async def serve(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        await asyncio.sleep(rng.uniform(0, 0.2))
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/"
    async with httpx2.AsyncClient(limits=httpx2.Limits(max_connections=5), timeout=httpx2.Timeout(5, pool=0.05)) as client:

        async def get():
            with contextlib.suppress(httpx2.PoolTimeout):
                await client.get(url)

        tasks = []
        for _ in range(300):
            tasks.append(asyncio.create_task(get()))
            await asyncio.sleep(0.001)
        await asyncio.gather(*tasks)
        assert [c.info() for c in client._transport._pool.connections if c.info() == "CONNECTING"] == []
    server.close()
