"""The import queue and ImportBot's worker, against a real Postgres.

Claiming rests on row locks, SKIP LOCKED and transactions ending when connections do, which only Postgres can show.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections import Counter
from pathlib import Path

import httpx
import psycopg
import pytest
import pytest_asyncio
import web

from openlibrary.core import async_db, import_queue
from openlibrary.utils.job_metrics import JobMetrics
from scripts.import_worker import CircuitBreaker, ImportClient, ImportWorker, LoginFailed, RetryTracker

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

INFOBASE_SCHEMA = Path(__file__).resolve().parents[2] / "core" / "infobase_schema.sql"


def import_tables_sql() -> str:
    """The import tables' DDL, from the schema production was made from."""
    sql = INFOBASE_SCHEMA.read_text()
    table = r"CREATE TABLE import_(?:batch|item) \(.*?\n\);"
    index = r"CREATE INDEX import_\w+ ON import_(?:batch|item)\([\w, ]+\);"
    statements = re.findall(f"{table}|{index}", sql, re.DOTALL)
    # Claiming the oldest pending row needs it, or Postgres walks past every imported row to find one.
    assert any("import_item_status_id" in statement for statement in statements)
    return "\n".join(statements)


async def connect() -> psycopg.AsyncConnection:
    """A connection outside the pool, for playing another worker or watching the table."""
    params = web.config.db_parameters
    return await psycopg.AsyncConnection.connect(
        dbname=params["db"], user=params["user"], password=params["pw"], host=params["host"], port=params["port"], autocommit=True
    )


@pytest_asyncio.fixture
async def queue(pg_db):
    await async_db.execute(import_tables_sql())
    await async_db.execute("INSERT INTO import_batch (id, name) VALUES (1, 'batch-1'), (2, 'batch-2')")


async def add_items(n: int, batch_id: int = 1, status: str = "pending") -> list[int]:
    rows = await async_db.fetch_all(
        """
        INSERT INTO import_item (batch_id, ia_id, data, status)
        SELECT %(batch)s, 'test:' || md5(random()::text), json_build_object('title', 'Book ' || i)::text, %(status)s
        FROM generate_series(1, %(n)s) AS i
        RETURNING id
        """,
        {"batch": batch_id, "n": n, "status": status},
    )
    return [row["id"] for row in rows]


async def rows() -> dict[int, dict]:
    return {row["id"]: row for row in await async_db.fetch_all("SELECT * FROM import_item ORDER BY id")}


class TestClaimIntegration:
    async def test_claims_the_oldest_pending_row(self, queue):
        await add_items(1, status="created")
        first, second = await add_items(2)
        async with import_queue.claim() as claimed:
            assert claimed.item.id == first
            assert json.loads(claimed.item.data) == {"title": "Book 1"}
        async with import_queue.claim(skip=[first]) as claimed:
            assert claimed.item.id == second

    async def test_yields_none_when_nothing_is_pending(self, queue):
        await add_items(2, status="failed")
        async with import_queue.claim() as claimed:
            assert claimed is None

    async def test_other_workers_skip_a_claimed_row_and_reading_it_doesnt_wait(self, queue):
        first, second = await add_items(2)
        other = await connect()
        try:
            async with import_queue.claim() as claimed:
                assert claimed.item.id == first
                async with other.transaction():
                    cursor = await other.execute("SELECT id FROM import_item WHERE status = 'pending' ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED")
                    assert (await cursor.fetchone())[0] == second
                # The import API's own lookups of the row it's importing.
                cursor = await other.execute("SELECT status FROM import_item WHERE id = %s", (first,))
                assert (await cursor.fetchone())[0] == "pending"
        finally:
            await other.close()

    async def test_finish_records_the_result(self, queue):
        created, failed = await add_items(2)
        async with import_queue.claim() as claimed:
            await claimed.finish("created", ol_key="/books/OL1M")
        async with import_queue.claim() as claimed:
            await claimed.finish("failed", error="invalid-value")
        after = await rows()
        assert (after[created]["status"], after[created]["ol_key"], after[created]["data"]) == ("created", "/books/OL1M", None)
        assert (after[failed]["status"], after[failed]["error"]) == ("failed", "invalid-value")
        # Kept, so the failed item can be retried.
        assert after[failed]["data"] is not None
        assert after[created]["import_time"] is not None

    async def test_import_time_is_utc(self, queue):
        await add_items(1)
        other = await connect()
        try:
            await other.execute("SET TIME ZONE 'Pacific/Kiritimati'")
            async with import_queue.claim() as claimed:
                await claimed.finish("created")
            cursor = await other.execute("SELECT abs(extract(epoch FROM (now() AT TIME ZONE 'UTC') - import_time)) FROM import_item")
            assert (await cursor.fetchone())[0] < 60
        finally:
            await other.close()

    async def test_released_rows_and_errors_leave_the_row_pending(self, queue):
        (item_id,) = await add_items(1)
        async with import_queue.claim() as claimed:
            await claimed.finish("created")
            await claimed.release()

        async def import_that_blows_up():
            async with import_queue.claim() as claimed:
                await claimed.finish("created")
                raise RuntimeError("the import blew up")

        with pytest.raises(RuntimeError):
            await import_that_blows_up()
        assert (await rows())[item_id]["status"] == "pending"

    async def test_a_cancelled_claim_gives_the_row_back(self, queue):
        (item_id,) = await add_items(1)
        holding = asyncio.Event()

        async def hold():
            async with import_queue.claim() as claimed:
                await claimed.finish("created")
                holding.set()
                await asyncio.sleep(60)

        task = asyncio.create_task(hold())
        await holding.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        async with import_queue.claim() as claimed:
            assert claimed.item.id == item_id

    async def test_a_dead_workers_row_is_pending_again(self, queue):
        """A killed process's connection drops, and Postgres rolls its transaction back."""
        (item_id,) = await add_items(1)
        worker = await connect()
        await worker.set_autocommit(False)
        cursor = await worker.execute("SELECT id, pg_backend_pid() FROM import_item WHERE status = 'pending' FOR UPDATE SKIP LOCKED")
        _, pid = await cursor.fetchone()
        await worker.execute("UPDATE import_item SET status = 'created' WHERE id = %s", (item_id,))
        async with import_queue.claim() as claimed:
            assert claimed is None
        await async_db.execute("SELECT pg_terminate_backend(%(pid)s)", {"pid": pid})
        for _ in range(50):
            async with import_queue.claim() as claimed:
                if claimed:
                    assert claimed.item.id == item_id
                    break
            await asyncio.sleep(0.1)
        else:
            pytest.fail("the dead worker's row stayed locked")
        assert (await rows())[item_id]["status"] == "pending"

    async def test_pausing_a_batch_takes_effect(self, queue):
        first, *_ = await add_items(3, batch_id=1)
        (other_batch,) = await add_items(1, batch_id=2)
        async with import_queue.claim() as claimed:
            assert claimed.item.id == first
            await claimed.finish("created")
        await async_db.execute("UPDATE import_item SET status = 'needs_review' WHERE batch_id = 1 AND status = 'pending'")
        async with import_queue.claim() as claimed:
            assert claimed.item.id == other_batch

    async def test_stats(self, queue):
        await add_items(3)
        await add_items(2, status="created")
        await async_db.execute("UPDATE import_item SET added_time = added_time - interval '1 hour' WHERE id = (SELECT min(id) FROM import_item)")
        stats = await import_queue.stats()
        assert stats.pending == 3
        assert 3500 < stats.oldest_pending_seconds < 3700

    async def test_stats_with_nothing_pending(self, queue):
        assert await import_queue.stats() == import_queue.QueueStats(pending=0, oldest_pending_seconds=0)


def created(title: str) -> httpx.Response:
    return httpx.Response(200, json={"success": True, "edition": {"key": f"/books/{title}", "status": "created"}})


class FakeImportAPI:
    """The import API as an httpx transport. ``respond`` maps a record's title to a response, or raises."""

    def __init__(self, respond=None, delay: float = 0, expire_first_session_after: int | None = None):
        self.respond = respond or created
        self.delay = delay
        self.expire_first_session_after = expire_first_session_after
        self.posts: Counter[str] = Counter()
        self.logins = 0
        self.in_flight = 0
        self.most_in_flight = 0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/account/login":
            self.logins += 1
            return httpx.Response(303, headers={"Set-Cookie": f"session={self.logins}; Path=/", "Location": "/"})
        session = int(request.headers["Cookie"].removeprefix("session="))
        if self.expire_first_session_after is not None and self.posts.total() >= self.expire_first_session_after and session == 1:
            return httpx.Response(403, text="Forbidden")
        title = json.loads(request.content)["title"]
        self.posts[title] += 1
        self.in_flight += 1
        self.most_in_flight = max(self.most_in_flight, self.in_flight)
        try:
            await asyncio.sleep(self.delay)
            return self.respond(title)
        finally:
            self.in_flight -= 1


class FakeMetrics(JobMetrics):
    """Keeps the numbers where tests can read them, and never pushes them."""

    def __init__(self):
        super().__init__("importbot")
        self.counts: Counter[tuple] = Counter()
        self.values: dict[tuple, float] = {}
        self.history: list[tuple] = []

    def inc(self, name, n=1, /, **labels):
        self.counts[(name, *sorted(labels.items()))] += n

    def set(self, name, value, /, **labels):
        self.values[(name, *sorted(labels.items()))] = value
        self.history.append((name, value))


async def wait_until(condition) -> None:
    """Wait for the worker to reach a state it has no event for."""
    while not condition():  # noqa: ASYNC110
        await asyncio.sleep(0.005)


async def run_worker(api: FakeImportAPI, *, concurrency: int = 4, during=None, **kwargs) -> FakeMetrics:
    """Run a worker on the queue until it's empty. ``during(worker)``, if given, runs alongside it."""
    metrics = FakeMetrics()
    await async_db.close_pool()
    await async_db.init_pool(max_size=concurrency + 2)
    async with httpx.AsyncClient(base_url="http://ol.test", transport=httpx.MockTransport(api)) as http:
        client = ImportClient(http, "importbot", "secret")
        await client.login()
        kwargs.setdefault("retries", RetryTracker(base_delay=0.01))
        kwargs.setdefault("breaker", CircuitBreaker(pause=0.05))
        kwargs.setdefault("until_empty", True)
        worker = ImportWorker(client, metrics, concurrency=concurrency, poll_seconds=0.01, **kwargs)
        await asyncio.wait_for(asyncio.gather(worker.run(), during(worker) if during else asyncio.sleep(0)), timeout=30)
    return metrics


class TestImportWorkerIntegration:
    async def test_imports_every_pending_row_exactly_once(self, queue):
        ids = await add_items(200)
        await add_items(5, status="created")
        api = FakeImportAPI(delay=0.005)
        metrics = await run_worker(api, concurrency=8)

        assert sum(api.posts.values()) == 200
        assert set(api.posts.values()) == {1}
        assert api.most_in_flight == 8
        after = await rows()
        assert {after[i]["status"] for i in ids} == {"created"}
        assert {after[i]["ol_key"] for i in ids} == {f"/books/Book {n}" for n in range(1, 201)}
        assert metrics.counts[("items", ("status", "created"))] == 200
        assert metrics.values[("pending",)] == 0

    async def test_two_workers_share_the_queue_without_overlap(self, queue):
        await add_items(100)
        api = FakeImportAPI(delay=0.005)
        await asyncio.gather(run_worker(api, concurrency=3), run_worker(api, concurrency=3))
        assert sum(api.posts.values()) == 100
        assert set(api.posts.values()) == {1}

    async def test_records_the_apis_answers(self, queue):
        await add_items(3)

        def respond(title):
            return {
                "Book 1": httpx.Response(400, json={"success": False, "error_code": "invalid-value"}),
                "Book 2": httpx.Response(200, json={"success": True, "edition": {"key": "/books/OL2M", "status": "modified"}}),
                "Book 3": httpx.Response(200, text="<html>not json</html>"),
            }[title]

        await run_worker(FakeImportAPI(respond))
        after = list((await rows()).values())
        assert [(r["status"], r["error"], r["ol_key"]) for r in after] == [
            ("failed", "invalid-value", None),
            ("modified", None, "/books/OL2M"),
            ("failed", "internal-error", None),
        ]

    async def test_retries_flaky_items_and_gives_up_on_broken_ones(self, queue):
        await add_items(20)
        failures: Counter[str] = Counter()

        def respond(title):
            if title == "Book 7":
                return httpx.Response(500, text="Internal Server Error")
            if title in ("Book 3", "Book 12") and failures[title] < 2:
                failures[title] += 1
                return httpx.Response(503, text="busy")
            return created(title)

        api = FakeImportAPI(respond)
        metrics = await run_worker(api)
        after = {json.loads(r["data"])["title"] if r["data"] else r["ol_key"].removeprefix("/books/"): r for r in (await rows()).values()}
        assert (after["Book 7"]["status"], after["Book 7"]["error"]) == ("failed", "internal-error")
        assert api.posts["Book 7"] == 4
        assert after["Book 3"]["status"] == after["Book 12"]["status"] == "created"
        assert api.posts["Book 3"] == api.posts["Book 12"] == 3
        assert sum(1 for r in after.values() if r["status"] == "created") == 19
        assert metrics.counts[("retries", ("reason", "internal-error"))] == 3

    async def test_an_outage_pauses_imports_without_failing_items(self, queue):
        await add_items(30)
        outage = {"on": True}
        calls_during_outage = Counter()

        def respond(title):
            if outage["on"]:
                calls_during_outage[title] += 1
                if calls_during_outage.total() >= 25:
                    outage["on"] = False
                raise httpx.ConnectError("connection refused")
            return created(title)

        api = FakeImportAPI(respond)
        metrics = await run_worker(api, breaker=CircuitBreaker(pause=0.02), retries=RetryTracker(base_delay=0.001))
        assert {r["status"] for r in (await rows()).values()} == {"created"}
        assert ("circuit_open", 1) in metrics.history

    async def test_an_outage_never_fails_an_item_even_with_too_few_items_to_pause(self, queue):
        (item_id,) = await add_items(1)
        unreachable_until = time.monotonic() + 1.5

        def respond(title):
            if time.monotonic() < unreachable_until:
                raise httpx.ConnectError("connection refused")
            return created(title)

        api = FakeImportAPI(respond)
        await run_worker(api, concurrency=1, retries=RetryTracker(base_delay=0.2))
        assert (await rows())[item_id]["status"] == "created"
        assert api.posts["Book 1"] > 4

    async def test_an_unexpected_error_is_retried_then_fails_the_item_alone(self, queue):
        await add_items(5)

        def respond(title):
            if title == "Book 2":
                raise ValueError("a bug")
            return created(title)

        api = FakeImportAPI(respond)
        await run_worker(api, concurrency=2)
        statuses = {json.loads(r["data"])["title"] if r["data"] else r["ol_key"]: (r["status"], r["error"]) for r in (await rows()).values()}
        assert statuses["Book 2"] == ("failed", "internal-error")
        assert api.posts["Book 2"] == 4
        assert sum(1 for status, _ in statuses.values() if status == "created") == 4

    async def test_until_empty_ends_when_a_row_waiting_for_a_retry_is_paused(self, queue):
        await add_items(3, batch_id=1)

        def respond(title):
            return httpx.Response(500) if title == "Book 2" else created(title)

        async def pause_once_book_2_failed(worker):
            await wait_until(worker.retries.items)
            await async_db.execute("UPDATE import_item SET status = 'needs_review' WHERE status = 'pending'")

        # Long enough that only the pause, not giving up, can end the run within the test's 30 seconds.
        await run_worker(FakeImportAPI(respond), retries=RetryTracker(base_delay=60), during=pause_once_book_2_failed)
        assert sorted(r["status"] for r in (await rows()).values()) == ["created", "created", "needs_review"]

    async def test_a_claimed_row_waiting_for_a_retry_is_given_back(self, queue):
        """Another loop can give a row back for a retry after this loop's claim chose which rows to skip."""
        (item_id,) = await add_items(1)
        retries = RetryTracker(base_delay=60)
        retries.record_failure(item_id)
        calls = []
        waiting = retries.waiting

        def waiting_but_stale_the_first_time():
            calls.append(1)
            return [] if len(calls) == 1 else waiting()

        retries.waiting = waiting_but_stale_the_first_time  # type: ignore[method-assign]
        api = FakeImportAPI()
        async with httpx.AsyncClient(base_url="http://ol.test", transport=httpx.MockTransport(api)) as http:
            client = ImportClient(http, "importbot", "secret")
            await client.login()
            worker = ImportWorker(client, FakeMetrics(), retries=retries)
            assert await worker._import_next() is True
        assert api.posts.total() == 0
        assert (await rows())[item_id]["status"] == "pending"

    async def test_a_stop_request_finishes_the_imports_under_way(self, queue):
        await add_items(100)

        async def stop_after_a_few(worker):
            await wait_until(lambda: worker.metrics.counts[("items", ("status", "created"))] >= 10)
            worker.request_stop()

        await run_worker(FakeImportAPI(delay=0.02), until_empty=False, during=stop_after_a_few)
        statuses = Counter(r["status"] for r in (await rows()).values())
        assert set(statuses) == {"created", "pending"}
        assert 10 <= statuses["created"] < 30
        async with import_queue.claim() as claimed:
            assert claimed is not None

    async def test_max_seconds_stops_claiming(self, queue):
        await add_items(500)
        await run_worker(FakeImportAPI(delay=0.02), max_seconds=0.3)
        statuses = Counter(r["status"] for r in (await rows()).values())
        assert 0 < statuses["created"] < 500
        assert statuses["created"] + statuses["pending"] == 500

    async def test_refusing_the_account_after_logging_in_again_stops_the_worker(self, queue):
        await add_items(5)
        api = FakeImportAPI(lambda title: httpx.Response(403, text="Forbidden"))
        with pytest.raises(ExceptionGroup) as raised:
            await run_worker(api, concurrency=2)
        assert raised.group_contains(LoginFailed)
        assert {r["status"] for r in (await rows()).values()} == {"pending"}

    async def test_an_expired_session_logs_in_again_once(self, queue):
        await add_items(20)
        api = FakeImportAPI(delay=0.01, expire_first_session_after=6)
        await run_worker(api, concurrency=4)
        assert {r["status"] for r in (await rows()).values()} == {"created"}
        assert sum(api.posts.values()) == 20
        # The first login, then one more however many loops found the session expired.
        assert api.logins == 2

    async def test_app_errors_across_items_pause_imports_without_failing_them(self, queue):
        """A 500 can be the item's fault, but 500s for many items at once mean the site is broken."""
        await add_items(30)
        # Long enough for an item's four attempts (after 0, 0.2, 0.6 and 1.4 seconds) to fail without the breaker.
        broken_until = time.monotonic() + 2

        def respond(title):
            if time.monotonic() < broken_until:
                return httpx.Response(500, text="Internal Server Error")
            return created(title)

        api = FakeImportAPI(respond, delay=0.005)
        await run_worker(api, breaker=CircuitBreaker(pause=0.05, max_pause=0.2), retries=RetryTracker(base_delay=0.2))
        assert {r["status"] for r in (await rows()).values()} == {"created"}
