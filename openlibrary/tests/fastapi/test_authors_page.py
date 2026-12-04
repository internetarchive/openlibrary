"""/authors on FastAPI, and its web.py handler while that still exists.

The shell around the page (user, flash messages, language) is tested in
``test_site_page.py``; these test the page's own body and inputs.
"""

import asyncio
from urllib.parse import parse_qsl, quote

import pytest
import web
from fastapi.testclient import TestClient

from openlibrary.core.jinja import render_jinja_template
from openlibrary.fastapi import authors as authors_page
from openlibrary.fastapi.authors import pages
from openlibrary.plugins.openlibrary import authors as webpy_authors
from openlibrary.plugins.worksearch.code import SearchResponse

AUTHORS = [
    {
        "key": "/authors/OL1A",
        "name": "Jane Austen",
        "work_count": 8,
        "birth_date": "1775",
        "death_date": "1817",
        "top_subjects": ["Fiction", "Romance"],
        "top_work": "<img src=x onerror=alert(1)>",
    },
    {
        "key": "/authors/OL2A",
        "name": "Mark Twain",
        "work_count": 1,
        "date": "1835-1910",
    },
]


def _solr_response() -> SearchResponse:
    return SearchResponse(
        facet_counts={},
        sort="random.hourly",
        docs=AUTHORS,
        num_found=len(AUTHORS),
        solr_select="",
        raw_resp={"response": {"start": 0}},
    )


@pytest.fixture
def client(site_page_app) -> TestClient:
    return TestClient(site_page_app(pages))


@pytest.fixture
def solr(monkeypatch) -> None:
    """Serve AUTHORS from Solr on both servers, without a Solr server."""

    async def fake_random_author_search_async(limit=10) -> SearchResponse:
        await asyncio.sleep(0)  # let concurrent requests interleave in the route
        return _solr_response()

    monkeypatch.setattr(authors_page, "random_author_search_async", fake_random_author_search_async)
    monkeypatch.setattr(webpy_authors, "random_author_search", _solr_response)


def test_concurrent_requests_each_get_only_their_own_page(site_page_app, webpy_leftovers, fetch_concurrently, solr):
    """The search field echoes this request's query, never another request's or web.py's leftovers."""
    n = 12
    responses = fetch_concurrently(site_page_app(pages), [(f"/authors?q=query-{i}", {}) for i in range(n)])
    for i, response in enumerate(responses):
        html = response.text
        assert response.status_code == 200
        assert webpy_leftovers not in html
        assert f'value="query-{i}"' in html
        assert not any(f'value="query-{j}"' in html for j in range(n) if j != i)


def test_authors_page_lists_authors_and_escapes_the_query(client, solr):
    payload = '"><script>alert(1)</script>'
    response = client.get(f"/authors?q={quote(payload)}")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    html = response.text
    assert "<title>Authors | Open Library</title>" in html
    assert "<h1>Authors</h1>" in html
    assert '<form action="/search/authors"' in html
    assert "<script>alert(1)" not in html
    assert 'value="&#34;&gt;&lt;script&gt;alert(1)&lt;/script&gt;"' in html
    assert '<a href="/authors/OL1A" class="larger">Jane Austen</a>' in html
    assert "1775 - 1817" in html
    assert "<b>8 books</b>" in html
    assert "<b>1 book</b>" in html
    assert "1835-1910" in html
    assert "including <i>&lt;img src=x onerror=alert(1)&gt;</i>" in html


def test_repeated_query_param_keeps_the_last_value(client, solr):
    html = client.get("/authors?q=first&q=last&unknown=1").text

    assert 'value="last"' in html
    assert 'value="first"' not in html


def _webpy_get(monkeypatch, path: str, query: str) -> None:
    for key, value in {"path": path, "env": {"QUERY_STRING": query, "REQUEST_METHOD": "GET"}}.items():
        monkeypatch.setattr(web.ctx, key, value, raising=False)


@pytest.mark.parametrize("query", ["", "q=tolkien", "q=a+b&x=1", "q=first&q=last"])
def test_webpy_handler_renders_the_fastapi_body(monkeypatch, request_context_fixture, solr, query):
    """Until web.py's handler is retired, both servers render the same page body."""
    request_context_fixture(lang="en")
    _webpy_get(monkeypatch, "/authors", query)

    result = webpy_authors.author().GET()

    assert result.title == "Authors"  # web.py's layout reads the title from here
    q = dict(parse_qsl(query)).get("q", "")
    assert str(result) == render_jinja_template("authors/index.html.jinja", results=_solr_response(), q=q)
