"""`/search/publishers` HTML page on FastAPI.

It renders `search/publishers.html.jinja`. The shell around the page is tested
in `test_site_page.py`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import httpx2
import pytest
import web
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openlibrary.fastapi.search import pages

if TYPE_CHECKING:
    import httpx2
    from fastapi import FastAPI


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI]) -> TestClient:
    return TestClient(site_page_app(pages))


def solr_result(*facets: tuple[str, int]) -> web.storage:
    """The shape `Solr.select_async` returns: a `facets` dict of `name`/`value`/`count` storages."""
    return web.storage(
        facets={"publisher_facet": [web.storage(name="publisher_facet", value=value, count=count) for value, count in facets]},
    )


def mock_solr(result: web.storage) -> MagicMock:
    solr = MagicMock()
    solr.select_async = AsyncMock(return_value=result)
    return solr


def test_page_without_query(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    solr = mock_solr(solr_result())
    monkeypatch.setattr("openlibrary.fastapi.search.get_solr", lambda: solr)
    response = client.get("/search/publishers")

    assert response.status_code == 200
    html = response.text
    assert "<title>Publisher search | Open Library</title>" in html
    assert "<h1>Publishers Search</h1>" in " ".join(html.split())
    # The form submits back to this page
    assert 'action=""' in html
    assert 'name="q"' in html
    # It reuses the shared search box, as the lists and subjects search pages do
    assert 'class="searchbox"' in html
    # A query still runs, but matches nothing, so there are no rows
    solr.select_async.assert_awaited_once_with(
        query={"publisher": "", "type": "work"},
        facets=["publisher_facet"],
        facet_mincount=1,
        facet_limit=25,
        facet_contains="",
        facet_contains_ignoreCase="true",
        rows=0,
        request_label="PUBLISHER_SEARCH",
    )


def test_page_title_leads_with_the_query(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    solr = mock_solr(solr_result())
    monkeypatch.setattr("openlibrary.fastapi.search.get_solr", lambda: solr)
    response = client.get("/search/publishers?q=penguin+%3Cstuff%3E")

    assert response.status_code == 200
    assert "<title>penguin &lt;stuff&gt; - Publisher search | Open Library</title>" in response.text


def test_page_results(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    solr = mock_solr(solr_result(("Penguin Books", 3), ("Solo Press", 1)))
    monkeypatch.setattr("openlibrary.fastapi.search.get_solr", lambda: solr)
    response = client.get("/search/publishers?q=penguin")

    assert response.status_code == 200
    html = response.text
    assert 'href="/publishers/Penguin_Books">Penguin Books</a>' in html
    assert 'href="/publishers/Solo_Press">Solo Press</a>' in html
    assert "3 books" in html
    assert "1 book" in html
    assert 'value="penguin"' in html
    solr.select_async.assert_awaited_once_with(
        query={"publisher": "penguin", "type": "work"},
        facets=["publisher_facet"],
        facet_mincount=1,
        facet_limit=25,
        facet_contains="penguin",
        facet_contains_ignoreCase="true",
        rows=0,
        request_label="PUBLISHER_SEARCH",
    )


def test_page_escapes_the_query_but_queries_solr_raw(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    solr = mock_solr(solr_result())
    monkeypatch.setattr("openlibrary.fastapi.search.get_solr", lambda: solr)
    response = client.get("/search/publishers?q=%22%3E%3Cscript%3E")

    assert response.status_code == 200
    assert 'value="&#34;&gt;&lt;script&gt;"' in response.text
    assert solr.select_async.call_args.kwargs["facet_contains"] == '"><script>'


def test_concurrent_requests_each_get_only_their_own_page(
    site_page_app: Callable[..., FastAPI],
    webpy_leftovers: str,
    fetch_concurrently: Callable[[FastAPI, list[tuple[str, dict[str, str]]]], list[httpx2.Response]],
    monkeypatch: pytest.MonkeyPatch,
):
    """The query comes from this request: never another request's, or web.py's leftovers."""

    async def select_async(**kwargs):
        return solr_result((f"Publisher {kwargs['facet_contains']}", 1))

    solr = MagicMock()
    solr.select_async = select_async
    monkeypatch.setattr("openlibrary.fastapi.search.get_solr", lambda: solr)
    n = 12
    responses = fetch_concurrently(site_page_app(pages), [(f"/search/publishers?q=query-{i}", {}) for i in range(n)])
    for i, response in enumerate(responses):
        html = response.text
        assert response.status_code == 200
        assert webpy_leftovers not in html
        assert f'value="query-{i}"' in html
        assert f'href="/publishers/Publisher_query-{i}"' in html
        assert not any(f'query-{j}"' in html for j in range(n) if j != i)
