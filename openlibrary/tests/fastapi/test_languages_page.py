"""`/languages` HTML page on FastAPI.

It renders `languages/index.html.jinja`. The shell around the page is tested
in `test_site_page.py`; these test the page's own body and inputs.
"""

from __future__ import annotations

from collections.abc import Callable
from html import unescape
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from openlibrary.fastapi.languages import pages
from openlibrary.plugins.worksearch import languages as languages_code

if TYPE_CHECKING:
    import httpx2
    from fastapi import FastAPI

NAMES = {"/languages/eng": "English", "/languages/fre": "French", "/languages/spa": "Spanish"}
COUNTS = [("/languages/eng", 3), ("/languages/fre", 1200), ("/languages/spa", 1)]
EBOOK_COUNTS = [("/languages/eng", 500), ("/languages/spa", 1)]


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI]) -> TestClient:
    return TestClient(site_page_app(pages))


@pytest.fixture
def language_data(monkeypatch: pytest.MonkeyPatch) -> None:
    """The language names and counts Solr and the database would return, without querying them."""

    async def get_summary():
        return {"work": COUNTS, "ebook": EBOOK_COUNTS, "names": {key: (name, {}) for key, name in NAMES.items()}}

    monkeypatch.setattr(languages_code, "get_language_summary", get_summary)


def test_page_lists_languages_by_work_count(client: TestClient, language_data):
    response = client.get("/languages")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    html = response.text
    assert "<title>Languages | Open Library</title>" in html
    assert "<h1>Languages</h1>" in html
    # Work count orders the list, and the sort menu opens on the default count sort
    assert html.index('href="/languages/fre"') < html.index('href="/languages/eng"') < html.index('href="/languages/spa"')
    assert 'class="sort-options"' in html
    assert 'value="count"' in html
    # Each language links to its works and borrowable ebook editions, with localized counts
    assert 'href="/search?q=language:fre">1,200 works</a>' in html
    assert 'href="/search?q=language:spa">1 work</a>' in html
    assert 'href="/search?q=language:eng+ebook_access:[borrowable TO *]">500 ebook editions</a>' in html
    assert 'href="/search?q=language:spa+ebook_access:[borrowable TO *]">1 ebook edition</a>' in html


def test_page_sorts_by_name_in_the_request_language(client: TestClient, language_data):
    response = client.get("/languages?sort=name")

    assert response.status_code == 200
    html = response.text
    assert html.index('href="/languages/eng"') < html.index('href="/languages/fre"') < html.index('href="/languages/spa"')
    assert 'value="name"' in html


@pytest.mark.parametrize("sort", ["bogus", ""])
def test_page_unknown_sort_falls_back_to_the_default(client: TestClient, language_data, sort: str):
    response = client.get(f"/languages?sort={sort}")

    assert response.status_code == 200
    html = response.text
    assert html.index('href="/languages/fre"') < html.index('href="/languages/eng"') < html.index('href="/languages/spa"')
    assert 'value="count"' in html


def test_page_repeated_sort_keeps_the_last_value(client: TestClient, language_data):
    response = client.get("/languages?sort=name&sort=count")

    assert response.status_code == 200
    assert 'value="count"' in response.text


def test_page_lists_languages_by_name_without_counts(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    names = {key: (name, {}) for key, name in reversed(NAMES.items())}
    monkeypatch.setattr(languages_code, "get_language_summary", AsyncMock(return_value=None))
    monkeypatch.setattr(languages_code, "get_language_names", AsyncMock(return_value=names))

    response = client.get("/languages")

    assert response.status_code == 200
    html = response.text
    assert html.index('href="/languages/eng"') < html.index('href="/languages/fre"') < html.index('href="/languages/spa"')
    assert "available right now" in html
    assert 'class="count"' not in html
    assert 'class="sort-options"' not in html


def test_concurrent_requests_each_get_only_their_own_sort_links(
    site_page_app: Callable[..., FastAPI],
    webpy_leftovers: str,
    fetch_concurrently: Callable[[FastAPI, list[tuple[str, dict[str, str]]]], list[httpx2.Response]],
    language_data,
):
    """The sort menu's links carry this request's query: never another request's, or web.py's leftovers."""
    n = 12
    responses = fetch_concurrently(site_page_app(pages), [(f"/languages?sort=name&x=query-{i:02d}", {}) for i in range(n)])
    for i, response in enumerate(responses):
        assert response.status_code == 200
        # The sort items are JSON in an attribute; unescape the attribute to read it
        text = unescape(response.text)
        assert webpy_leftovers not in text
        assert f'"url": "/languages?x=query-{i:02d}"' in text
        assert not any(f"x=query-{j:02d}" in text for j in range(n) if j != i)
