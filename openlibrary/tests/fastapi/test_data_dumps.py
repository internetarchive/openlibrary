import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock, patch

import httpx2
import pytest
from fastapi.testclient import TestClient

from openlibrary.core import async_cache
from openlibrary.fastapi import data_dumps
from openlibrary.utils.async_utils import async_bridge


def ia_response(*identifiers: str, status: int = 200) -> httpx2.Response:
    return httpx2.Response(
        status,
        request=httpx2.Request("GET", data_dumps.IA_BASE_URL),
        json={"response": {"docs": [{"identifier": identifier} for identifier in identifiers]}},
    )


async def end_rate_limit() -> None:
    """As if 5 minutes had passed since archive.org was last asked."""
    await async_cache.local_cache.delete_match("rate_limit:*")


@pytest.fixture
def fetch_dumps(monkeypatch):
    async_bridge.run(async_cache.local_cache.clear())
    get = AsyncMock(return_value=ia_response("ol_dump_2026-12-01", "ol_cdump_2026-12-02", "ol_dump_2026-11-01"))
    monkeypatch.setattr(data_dumps, "get_async_session", lambda: Mock(get=get))
    yield get
    async_bridge.run(async_cache.local_cache.clear())


@pytest.fixture
def client(site_page_app, fetch_dumps) -> TestClient:
    return TestClient(site_page_app(data_dumps.pages), follow_redirects=False)


@pytest.mark.parametrize(
    ("path", "item", "filename"),
    [
        ("ol_dump_latest", "ol_dump_2026-12-01", "ol_dump_2026-12-01"),
        ("ol_dump_works_latest", "ol_dump_2026-12-01", "ol_dump_works_2026-12-01"),
        ("ol_dump_covers_metadata_latest", "ol_dump_2026-12-01", "ol_dump_covers_metadata_2026-12-01"),
        ("ol_dump_2026-11-01", "ol_dump_2026-11-01", "ol_dump_2026-11-01"),
        ("ol_dump_reading-log_2026-11-01", "ol_dump_2026-11-01", "ol_dump_reading-log_2026-11-01"),
        ("ol_cdump_latest", "ol_cdump_2026-12-02", "ol_cdump_2026-12-02"),
        ("ol_cdump_2026-12-02", "ol_cdump_2026-12-02", "ol_cdump_2026-12-02"),
    ],
)
def test_dump_redirects_to_archive_org(client, path, item, filename):
    for method in ("GET", "HEAD"):
        response = client.request(method, f"/data/{path}.txt.gz")
        assert response.status_code == 302
        assert response.headers["location"] == f"{data_dumps.IA_BASE_URL}/download/{item}/{filename}.txt.gz"


@pytest.mark.parametrize(
    "path",
    [
        "ol_dump_works_2000-01-01",
        "ol_cdump_2000-01-01",
        "ol_dump_nosuchtype_latest",
        "ol_dump_works_2026-12-1",
        "ol_dump_works",
        "ol_cdump_works_latest",
    ],
)
def test_unknown_dump_is_not_found(client, path):
    assert client.get(f"/data/{path}.txt.gz").status_code == 404


def test_type_is_added_only_to_the_start_of_the_item_name(client, fetch_dumps):
    fetch_dumps.return_value = ia_response("ol_dump_2026-12-01_ol_dump")
    response = client.get("/data/ol_dump_works_latest.txt.gz")
    assert response.headers["location"].endswith("/ol_dump_2026-12-01_ol_dump/ol_dump_works_2026-12-01_ol_dump.txt.gz")


def test_latest_dump_is_not_found_when_archive_org_lists_none(client, fetch_dumps):
    fetch_dumps.return_value = ia_response()
    assert client.get("/data/ol_dump_latest.txt.gz").status_code == 404
    assert client.get("/data/ol_cdump_latest.txt.gz").status_code == 404


def test_dump_redirects_share_the_cached_listing(client, fetch_dumps):
    for path in ("ol_dump_latest", "ol_dump_works_2026-11-01", "ol_cdump_latest"):
        assert client.get(f"/data/{path}.txt.gz").status_code == 302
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
        original = await data_dumps.get_ol_dumps()
        fetch_dumps.side_effect = refresh
        now += timedelta(minutes=29)
        assert await data_dumps.get_ol_dumps() == original
        fetch_dumps.assert_awaited_once()

        now += timedelta(minutes=2)
        await end_rate_limit()
        try:
            assert await data_dumps.get_ol_dumps() == original
            await asyncio.wait_for(started.wait(), timeout=2)
            assert await data_dumps.get_ol_dumps() == original
            assert fetch_dumps.await_count == 2
        finally:
            finish.set()

        assert refresh_task is not None
        await asyncio.wait_for(refresh_task, timeout=2)
        assert await data_dumps.get_ol_dumps() == ["ol_dump_2026-12-17"]


@pytest.mark.parametrize(
    "failure",
    [
        httpx2.ConnectError("connection refused"),
        ia_response(status=503),
        httpx2.Response(200, request=httpx2.Request("GET", data_dumps.IA_BASE_URL), text="<html>"),
        httpx2.Response(200, request=httpx2.Request("GET", data_dumps.IA_BASE_URL), json={"error": "bad query"}),
    ],
    ids=["no connection", "503", "not JSON", "error in a 200"],
)
def test_dumps_are_unavailable_until_archive_org_answers(client, fetch_dumps, failure):
    listing = fetch_dumps.return_value
    fetch_dumps.side_effect = [failure, listing]
    # The second request doesn't ask archive.org again so soon.
    for _ in range(2):
        assert client.get("/data/ol_dump_latest.txt.gz").status_code == 503
    fetch_dumps.assert_awaited_once()
    assert client.get("/data/ol_dump_nosuchtype_latest.txt.gz").status_code == 404

    # The failure isn't cached, so the next try after the rate limit works.
    async_bridge.run(end_rate_limit())
    assert client.get("/data/ol_dump_latest.txt.gz").status_code == 302


@pytest.mark.asyncio
async def test_last_good_listing_survives_a_failed_refresh(fetch_dumps):
    now = datetime(2026, 12, 17, tzinfo=UTC)
    failed = asyncio.Event()

    async def fail(*args, **kwargs):
        failed.set()
        return ia_response(status=503)

    with patch("cashews.decorators.cache.early.datetime", wraps=datetime) as clock:
        clock.now.side_effect = lambda tz: now
        original = await data_dumps.get_ol_dumps()
        assert original
        await end_rate_limit()
        fetch_dumps.side_effect = fail
        now += timedelta(minutes=31)
        assert await data_dumps.get_ol_dumps() == original
        await asyncio.wait_for(failed.wait(), timeout=2)
        await asyncio.sleep(0.01)
        assert await data_dumps.get_ol_dumps() == original
