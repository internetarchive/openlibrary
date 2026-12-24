import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock, patch

import httpx2
import pytest
import web

from openlibrary.core import async_cache
from openlibrary.plugins.upstream import data
from openlibrary.utils.async_utils import async_bridge


def ia_response(*identifiers: str, status: int = 200) -> httpx2.Response:
    return httpx2.Response(
        status,
        request=httpx2.Request("GET", data.IA_BASE_URL),
        json={"response": {"docs": [{"identifier": identifier} for identifier in identifiers]}},
    )


@pytest.fixture
def fetch_dumps(monkeypatch):
    async_bridge.run(async_cache.local_cache.clear())
    get = AsyncMock(return_value=ia_response("ol_dump_2026-12-01", "ol_cdump_2026-12-02", "ol_dump_2026-11-01"))
    monkeypatch.setattr(data, "get_async_session", lambda: Mock(get=get))
    yield get
    async_bridge.run(async_cache.local_cache.clear())


def test_dump_redirects_share_the_cached_listing(fetch_dumps):
    app = web.application(
        (
            data.ol_dump_latest.path,
            "ol_dump_latest",
            data.ol_cdump_latest.path,
            "ol_cdump_latest",
            data.ol_dumps.path,
            "ol_dumps",
            data.ol_cdumps.path,
            "ol_cdumps",
        ),
        vars(data),
    )
    for path, item, filename in (
        ("ol_dump_works_latest", "ol_dump_2026-12-01", "ol_dump_works_2026-12-01"),
        ("ol_cdump_latest", "ol_cdump_2026-12-02", "ol_cdump_2026-12-02"),
        ("ol_dump_editions_2026-11-01", "ol_dump_2026-11-01", "ol_dump_editions_2026-11-01"),
        ("ol_cdump_2026-12-02", "ol_cdump_2026-12-02", "ol_cdump_2026-12-02"),
    ):
        response = app.request(f"/data/{path}.txt.gz")
        assert response.status == "302 Found"
        assert response.headers["Location"] == f"{data.IA_BASE_URL}/download/{item}/{filename}.txt.gz"
    assert app.request("/data/ol_dump_works_2000-01-01.txt.gz").status == "404 Not Found"
    fetch_dumps.assert_awaited_once()


@pytest.mark.asyncio
async def test_dump_listing_refreshes_after_thirty_minutes(fetch_dumps):
    started, finish = asyncio.Event(), asyncio.Event()
    now = datetime(2026, 12, 17, tzinfo=UTC)
    refresh_task: asyncio.Task | None = None

    async def refresh(*args, **kwargs):
        nonlocal refresh_task
        refresh_task = asyncio.current_task()
        started.set()
        await finish.wait()
        return ia_response("ol_dump_2026-12-17")

    with patch("cashews.decorators.cache.early.datetime", wraps=datetime) as clock:
        clock.now.side_effect = lambda tz: now
        original = await data.get_ol_dumps_async()
        fetch_dumps.side_effect = refresh
        now += timedelta(minutes=29)
        assert await data.get_ol_dumps_async() == original
        fetch_dumps.assert_awaited_once()

        now += timedelta(minutes=2)
        try:
            assert await data.get_ol_dumps_async() == original
            await asyncio.wait_for(started.wait(), timeout=2)
            assert await data.get_ol_dumps_async() == original
            assert fetch_dumps.await_count == 2
        finally:
            finish.set()

        assert refresh_task is not None
        await asyncio.wait_for(refresh_task, timeout=2)
        assert await data.get_ol_dumps_async() == ["ol_dump_2026-12-17"]


@pytest.mark.asyncio
async def test_failed_initial_dump_fetch_is_not_cached(fetch_dumps):
    fetch_dumps.side_effect = [ia_response(status=503), ia_response("ol_dump_2026-12-01")]
    with pytest.raises(httpx2.HTTPStatusError):
        await data.get_ol_dumps_async()
    assert await data.get_ol_dumps_async() == ["ol_dump_2026-12-01"]
    assert fetch_dumps.await_count == 2
