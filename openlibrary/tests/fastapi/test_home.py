"""`/` on FastAPI. The shell around the page is tested in ``test_site_page.py``."""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import Callable
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import httpx2
import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient

from openlibrary.core import async_cache
from openlibrary.fastapi import home
from openlibrary.plugins.openlibrary import home as home_plugin
from openlibrary.plugins.openlibrary import home_genres
from openlibrary.plugins.upstream import utils

if TYPE_CHECKING:
    from fastapi import FastAPI

POSTS = [{"title": "Tips & <b>tricks</b>", "link": "https://blog.openlibrary.org/tips", "pubdate": dt.datetime(2011, 1, 1)}]


@pytest.fixture
def sources(monkeypatch: pytest.MonkeyPatch) -> dict[str, AsyncMock]:
    """The page's slow inputs, answering normally. Set a return_value to None for a source that is down."""
    asyncio.run(async_cache.local_cache.clear())
    languages = [{"key": "/languages/eng", "code": "eng", "identifiers": {"iso_639_1": ["en"]}}]
    read_languages = AsyncMock(return_value=languages)
    monkeypatch.setattr(home_plugin, "latest_data_of_type", read_languages)
    mocks = {
        "get_featured_tile_covers": AsyncMock(return_value=[101, 102, 103]),
        "get_library_counts": AsyncMock(return_value={"members": [100] * 34}),
        "get_blog_posts": AsyncMock(return_value=POSTS),
    }
    for name, mock in mocks.items():
        monkeypatch.setattr(home, name, mock)
    return {**mocks, "latest_data_of_type": read_languages}


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI], sources: dict[str, AsyncMock]) -> TestClient:
    return TestClient(site_page_app(home.pages))


def select_one(soup: BeautifulSoup, selector: str) -> Tag:
    tag = soup.select_one(selector)
    assert tag, f"Nothing matches {selector}"
    return tag


def test_home_page(client: TestClient):
    response = client.get("/")
    assert response.status_code == 200
    html = response.text
    soup = BeautifulSoup(html, "lxml")
    assert "<title>Welcome to Open Library | Open Library</title>" in html
    assert '<meta property="og:title" content="OpenLibrary.org" />' in html
    assert "page-home.css" in html
    assert soup.select_one("#bookPreview")
    assert select_one(soup, "#home-now-title").text == "Welcome back"
    assert len(soup.select(".tutorial__item")) == 7
    assert "101-M.jpg" in str(soup.select_one(".browse-stacks__tile"))
    assert select_one(soup, ".library-stat__value").text == "2.8K"
    post = select_one(soup, "#olBlog a")
    assert (post["href"], post.text) == ("https://blog.openlibrary.org/tips", "Tips & <b>tricks</b>")


def test_sources_that_are_down_cost_their_section_not_the_page(client: TestClient, sources: dict[str, AsyncMock]):
    sources.pop("latest_data_of_type").side_effect = ConnectionError("db down")
    for mock in sources.values():
        mock.return_value = None
    response = client.get("/")
    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "lxml")
    picked = home_genres.load_tile_covers()["featured"][0]
    assert f"/{picked}-M.jpg" in str(soup.select_one(".browse-stacks__tile"))
    assert soup.select_one(".library-row--solo")
    assert not soup.select(".library-stat")
    assert not soup.select("#olBlog li")


def test_languages_are_awaited_not_read_through_infobase(client: TestClient, sources: dict[str, AsyncMock], monkeypatch: pytest.MonkeyPatch):
    def sync_lookup(*args):
        raise AssertionError("looked up a language on the event loop")

    monkeypatch.setattr(utils, "convert_iso_to_marc", sync_lookup)
    monkeypatch.setattr(utils, "get_languages", sync_lookup)
    assert client.get("/").status_code == 200
    sources["latest_data_of_type"].assert_awaited_once_with("/type/language")


def test_concurrent_readers_are_each_greeted_by_their_own_name(
    site_page_app: Callable[..., FastAPI],
    sources: dict[str, AsyncMock],
    webpy_leftovers: str,
    monkeypatch: pytest.MonkeyPatch,
    fetch_concurrently: Callable[[FastAPI, list[tuple[str, dict[str, str]]]], list[httpx2.Response]],
):
    # The fake users' display names are their usernames, which greeting_name() leaves out.
    monkeypatch.setattr(home, "greeting_name", lambda user: f"Name of {user.key}." if user else "")
    readers = [f"reader-{i}" for i in range(12)]
    responses = fetch_concurrently(site_page_app(home.pages), [("/", {"x-user": reader}) for reader in readers])
    for reader, response in zip(readers, responses, strict=True):
        assert response.status_code == 200
        assert webpy_leftovers not in response.text
        heading = select_one(BeautifulSoup(response.text, "lxml"), "#home-now-title")
        assert heading.text == f"Welcome back, Name of /people/{reader}."


def test_orphaned_cache_lock_does_not_hang_the_page(site_page_app: Callable[..., FastAPI], monkeypatch: pytest.MonkeyPatch, sources: dict[str, AsyncMock]):
    monkeypatch.setattr(async_cache, "LOCK_WAIT_SECONDS", 0.1, raising=False)
    monkeypatch.setattr(home, "get_featured_tile_covers", home_plugin.get_featured_tile_covers)
    monkeypatch.setattr(home_plugin, "work_search_async", AsyncMock(return_value={"docs": []}))

    async def request_page() -> int:
        await async_cache.cache.clear()
        await async_cache.local_cache.clear()
        await async_cache.cache.set_lock(f"lock:{home_plugin.__name__}:get_featured_tile_covers", "a holder that died", expire=3600)
        transport = httpx2.ASGITransport(app=site_page_app(home.pages))
        async with asyncio.timeout(5), httpx2.AsyncClient(transport=transport, base_url="http://testserver") as http:
            return (await http.get("/")).status_code

    assert asyncio.run(request_page()) == 200
