from unittest.mock import AsyncMock, Mock

import httpx2
import pytest
from fastapi import FastAPI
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


@pytest.fixture
def fetch_dumps(monkeypatch):
    async_bridge.run(async_cache.cache.clear())
    get = AsyncMock(return_value=ia_response("ol_dump_2026-12-01", "ol_cdump_2026-12-02", "ol_dump_2026-11-01"))
    monkeypatch.setattr(data_dumps, "get_async_session", lambda: Mock(get=get))
    yield get
    async_bridge.run(async_cache.cache.clear())


@pytest.fixture
def client(fetch_dumps) -> TestClient:
    app = FastAPI()
    app.include_router(data_dumps.router)
    return TestClient(app, follow_redirects=False)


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


@pytest.mark.parametrize("path", ["ol_dump_2000-01-01", "ol_dump_works_2000-01-01", "ol_cdump_2000-01-01"])
def test_missing_dump_is_not_found(client, path):
    assert client.get(f"/data/{path}.txt.gz").status_code == 404


@pytest.mark.parametrize("path", ["ol_dump_nosuchtype_latest", "ol_dump_works_2026-12-1", "ol_dump_works", "ol_cdump_works_latest"])
def test_malformed_dump_name_is_rejected(client, path):
    assert client.get(f"/data/{path}.txt.gz").status_code == 422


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


def test_failed_listing_is_not_cached(client, fetch_dumps):
    fetch_dumps.side_effect = [ia_response(status=503), fetch_dumps.return_value]
    with pytest.raises(httpx2.HTTPStatusError):
        client.get("/data/ol_dump_latest.txt.gz")
    assert client.get("/data/ol_dump_latest.txt.gz").status_code == 302
