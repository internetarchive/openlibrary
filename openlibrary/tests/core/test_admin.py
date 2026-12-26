from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx2
import pytest

from openlibrary.core import admin, async_cache, async_db


@pytest.mark.asyncio
async def test_get_unique_logins_since_is_cached_per_argument():
    await async_cache.cache.clear()
    with patch.object(admin, "fetch_val", AsyncMock(side_effect=[5, 7, None])) as fetch_val:
        assert await admin.get_unique_logins_since() == 5
        assert await admin.get_unique_logins_since() == 5
        assert fetch_val.await_count == 1

        assert await admin.get_unique_logins_since(7) == 7
        assert await admin.get_unique_logins_since(since_days=1) == 0
        assert fetch_val.await_count == 3


DOCS = {f"2026-10-0{day}": {"_key": f"counts-2026-10-0{day}", "members": day} for day in range(1, 5)}


class TestGetStats:
    @pytest.fixture(autouse=True)
    def count_docs(self, monkeypatch):
        monkeypatch.setattr(admin, "read_count_docs_by_day", AsyncMock(return_value=DOCS))

    @pytest.fixture
    def graphite(self, monkeypatch):
        """Graphite's answer, by its handler; the requests it got are in `.requests`."""

        def use(handler):
            requests = []

            def handle(request):
                requests.append(request)
                return handler(request)

            client = httpx2.AsyncClient(transport=httpx2.MockTransport(handle))
            monkeypatch.setattr(admin, "get_graphite_client", lambda: client)
            return requests

        return use

    @pytest.mark.asyncio
    async def test_loans_come_from_graphite(self, graphite):
        requests = graphite(lambda request: httpx2.Response(200, json=[{"datapoints": [[5, 100], [7, 200], [None, 300]]}]))
        stats = await admin.get_stats_async(4)
        assert stats["loans"].has_counts(4)
        assert stats["loans"].get_counts(2) == [[200_000, 7], [300_000, 0]]
        assert stats["members"].get_summary(4) == 10
        assert (requests[0].url.params["target"], requests[0].url.params["from"]) == ('hitcount(stats.ol.loans.bookreader, "1d")', "-4days")

        await admin.get_stats_async(4)
        assert len(requests) == 1  # cached

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answer", [httpx2.Response(503), httpx2.Response(200, text="<html>"), httpx2.Response(200, json=[])])
    async def test_without_graphite_the_rest_still_counts(self, graphite, answer):
        requests = graphite(lambda request: answer)
        for _ in range(2):
            stats = await admin.get_stats_async(4)
            assert not stats["loans"].has_counts(4)
            assert stats["members"].get_summary(4) == 10
        assert len(requests) == 1  # the failure is cached too

    def test_sync_callers_get_the_same_stats(self, graphite):
        graphite(lambda request: httpx2.Response(503))
        assert admin.get_stats(4)["members"].get_summary(4) == 10
        assert admin.get_count_docs(4) == list(DOCS.values())


@pytest.fixture
def store_ddl():
    # The store table belongs to Infobase, outside pg_db's feature schema.
    schema = (Path(__file__).resolve().parents[2] / "core" / "infobase_schema.sql").read_text()
    start = schema.index("create table store (")
    return schema[start : schema.index("\n);", start) + len("\n);")]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_read_count_docs_by_day(pg_db, store_ddl):
    await async_db.execute(store_ddl)
    today = datetime.now(UTC).date()
    earlier = today - timedelta(days=2)
    await async_db.execute(
        """INSERT INTO store (id, key, json) VALUES
            (2, %(today)s, '{"book_edits": 0}'),
            (1, %(earlier)s, '{"initiatives": {"test": {"open": 4}}}'),
            (3, %(old)s, '{}'),
            (4, %(future)s, '{}'),
            (5, 'unrelated', '{}')""",
        {
            "today": f"counts-{today}",
            "earlier": f"counts-{earlier}",
            "old": f"counts-{today - timedelta(days=3)}",
            "future": f"counts-{today + timedelta(days=1)}",
        },
    )
    docs = await admin.read_count_docs_by_day(3)
    assert list(docs) == [str(earlier), str(today)]
    assert docs == {
        str(earlier): {"initiatives": {"test": {"open": 4}}, "_key": f"counts-{earlier}", "_rev": "1"},
        str(today): {"book_edits": 0, "_key": f"counts-{today}", "_rev": "2"},
    }
