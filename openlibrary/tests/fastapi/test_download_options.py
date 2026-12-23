"""Tests for GET /download_options/ia/{ocaid}.json."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING
from unittest.mock import Mock

import httpx2
import pytest
from fastapi.testclient import TestClient

from openlibrary.core import async_cache, ia

if TYPE_CHECKING:
    from fastapi.testclient import TestClient


def item(collection, *filenames, private=False):
    """An archive.org metadata response."""
    files = [{"name": name, **({"private": "true"} if private else {})} for name in filenames]
    return httpx2.Response(200, json={"metadata": {"collection": collection}, "files": files})


@pytest.fixture
def archive_org(monkeypatch: pytest.MonkeyPatch):
    """The handler answering ``ia.get_async_session()`` requests."""
    asyncio.run(async_cache.cache.clear())
    handler = Mock()
    monkeypatch.setattr(ia, "get_async_session", lambda: httpx2.AsyncClient(transport=httpx2.MockTransport(handler)))
    return handler


def test_links_only_the_files_the_item_has(fastapi_client: TestClient, archive_org):
    archive_org.return_value = item("americana", "foo_bw.pdf", "foo.pdf", "My Book.epub")
    response = fastapi_client.get("/download_options/ia/foo.json")
    assert response.json() == {
        "restricted": False,
        "formats": {
            "pdf": "https://archive.org/download/foo/foo.pdf",
            "txt": None,
            "epub": "https://archive.org/download/foo/My%20Book.epub",
            "mobi": None,
        },
    }


@pytest.mark.parametrize(
    "response_item",
    [item("printdisabled", "foo.pdf"), item("inlibrary", "foo.pdf", private=True)],
)
def test_restricted_item_has_no_links(fastapi_client: TestClient, archive_org, response_item):
    archive_org.return_value = response_item
    response = fastapi_client.get("/download_options/ia/foo.json")
    assert response.json() == {"restricted": True, "formats": {"pdf": None, "txt": None, "epub": None, "mobi": None}}


def test_dark_item_has_no_links(fastapi_client: TestClient, archive_org):
    archive_org.return_value = httpx2.Response(200, json={"is_dark": True})
    response = fastapi_client.get("/download_options/ia/foo.json")
    assert response.json() == {"restricted": True, "formats": {"pdf": None, "txt": None, "epub": None, "mobi": None}}


def test_missing_metadata_is_an_uncacheable_error_and_not_asked_again(fastapi_client: TestClient, archive_org):
    archive_org.return_value = httpx2.Response(200, json={})
    for _ in range(2):
        response = fastapi_client.get("/download_options/ia/foo.json")
        assert response.status_code == 503
        assert response.headers["Cache-Control"] == "no-store"
    archive_org.assert_called_once()


def test_rejects_what_is_not_an_identifier(fastapi_client: TestClient, archive_org):
    assert fastapi_client.get("/download_options/ia/foo%3Fbar.json").status_code == 422
    archive_org.assert_not_called()


def test_concurrent_first_lookups_share_one_fetch(archive_org):
    archive_org.return_value = item("americana", "foo.pdf")

    async def lookups():
        return await asyncio.gather(*(ia.get_download_options("foo") for _ in range(5)))

    results = asyncio.run(lookups())
    assert all(result == results[0] for result in results)
    archive_org.assert_called_once()


def test_failure_is_not_retried_straight_away(fastapi_client: TestClient, archive_org):
    archive_org.side_effect = httpx2.ReadTimeout("slow")
    assert fastapi_client.get("/download_options/ia/foo.json").status_code == 503
    assert fastapi_client.get("/download_options/ia/foo.json").status_code == 503
    archive_org.assert_called_once()
