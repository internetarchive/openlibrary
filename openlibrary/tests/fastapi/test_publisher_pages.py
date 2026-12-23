"""`/publishers` and `/publishers/<name>` pages on FastAPI.

The shell around the pages is tested in `test_site_page.py`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import httpx2
import pytest
import web
from fastapi import FastAPI
from fastapi.testclient import TestClient

# The web.py plugin setup, which loads plugins.openlibrary.partials before
# fastapi.publishers imports its carousel helper from there.
import openlibrary.plugins.openlibrary.code  # noqa: F401
from openlibrary.fastapi.publishers import pages

if TYPE_CHECKING:
    import httpx2
    from fastapi import FastAPI


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI]) -> TestClient:
    return TestClient(site_page_app(pages))


def publisher_subject(**overrides) -> web.storage:
    """The fields `publishers/view.html.jinja` reads, as `get_subject(details=True)` returns them."""
    subject = web.storage(
        key="/publishers/Penguin Books",
        name="Penguin Books",
        subject_type="publisher",
        solr_query='publisher_facet:"Penguin Books"',
        work_count=1234,
        ebook_count=3,
        publishing_history=[[1935, 2], [1936, 5]],
        subjects=[web.storage(key="/subjects/penguins", name="penguins", count=7)],
        places=[],
        people=[],
        times=[],
        authors=[web.storage(key="/authors/OL1A", name="A. Author", count=11)],
    )
    subject.update(overrides)
    return subject


def mock_subject(monkeypatch: pytest.MonkeyPatch, subject) -> AsyncMock:
    get_subject = AsyncMock(return_value=subject)
    monkeypatch.setattr("openlibrary.fastapi.publishers.get_subject_async", get_subject)
    return get_subject


def test_index_page(client: TestClient):
    response = client.get("/publishers")

    assert response.status_code == 200
    html = response.text
    assert "<h1>Publishers</h1>" in html
    # No explicit title, so the shell uses the path
    assert "<title>publishers | Open Library</title>" in html
    assert 'action="/search/publishers"' in html
    assert 'name="q"' in html


def test_publisher_page(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    get_subject = mock_subject(monkeypatch, publisher_subject())
    response = client.get("/publishers/Penguin_Books")

    assert response.status_code == 200
    html = response.text
    get_subject.assert_awaited_once_with("/publishers/Penguin Books", details=True, limit=0, request_label="SUBJECT_ENGINE_PAGE")
    assert "<title>Publisher: Penguin Books | Open Library</title>" in html
    assert "1234 works" in html
    assert "3 ebooks" in html
    # The chart data publishing-history.js reads
    assert 'id="graph-json-chartPubHistory">[[1935, 2], [1936, 5]]' in html
    # Subject chips and author counts come from the facets
    assert 'href="/subjects/penguins"' in html
    assert 'href="/authors/OL1A"' in html
    assert "11 books" in html
    # The carousel is the lazy placeholder the Templetor macro used to render
    assert 'class="lazy-carousel"' in html
    assert "publisher_facet" in html


def test_underscores_become_spaces_in_the_key(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    get_subject = mock_subject(monkeypatch, publisher_subject())
    client.get("/publishers/Dover_Publications")

    assert get_subject.call_args.args == ("/publishers/Dover Publications",)


def test_publisher_without_works_is_404(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    mock_subject(monkeypatch, publisher_subject(work_count=0))
    response = client.get("/publishers/Penguin_Books")

    assert response.status_code == 404
    html = response.text
    assert "find any books published by Penguin Books" in html
    # The "Try something else?" search box has an accessible name
    assert 'aria-label="Search publishers"' in html
    # No explicit title, so the shell uses the path
    assert "<title>publishers/Penguin_Books | Open Library</title>" in html


def test_concurrent_requests_each_get_only_their_own_page(
    site_page_app: Callable[..., FastAPI],
    webpy_leftovers: str,
    fetch_concurrently: Callable[[FastAPI, list[tuple[str, dict[str, str]]]], list[httpx2.Response]],
    monkeypatch: pytest.MonkeyPatch,
):
    """The publisher comes from this request: never another request's, or web.py's leftovers."""

    async def get_subject(key, **kwargs):
        name = key.removeprefix("/publishers/")
        return publisher_subject(key=key, name=name, solr_query=f'publisher_facet:"{name}"')

    monkeypatch.setattr("openlibrary.fastapi.publishers.get_subject_async", get_subject)
    n = 12
    responses = fetch_concurrently(site_page_app(pages), [(f"/publishers/Press_{i}", {}) for i in range(n)])
    for i, response in enumerate(responses):
        html = response.text
        assert response.status_code == 200
        assert webpy_leftovers not in html
        assert f"<title>Publisher: Press {i} | Open Library</title>" in html
        assert not any(f"Press {j}<" in html or f"Press {j} |" in html for j in range(n) if j != i)
