"""`/languages` HTML page on FastAPI, and its web.py handler while that still exists.

It renders `languages/index.html.jinja`, as does the web.py handler until ops
routes /languages to FastAPI in production. The shell around the page is tested
in `test_site_page.py`; these test the page's own body and inputs.
"""

from html import unescape

import pytest
import web
from fastapi.testclient import TestClient

from openlibrary.core.helpers import commify
from openlibrary.core.jinja import render_jinja_template
from openlibrary.fastapi.languages import pages
from openlibrary.plugins.worksearch import languages as languages_code
from openlibrary.plugins.worksearch.sort_menu import SortMenu
from openlibrary.utils.async_utils import async_bridge

NAMES = {"/languages/eng": "English", "/languages/fre": "French", "/languages/spa": "Spanish"}
COUNTS = [("/languages/eng", 3), ("/languages/fre", 1200), ("/languages/spa", 1)]
EBOOK_COUNTS = [("/languages/eng", 500), ("/languages/spa", 1)]


@pytest.fixture
def client(site_page_app) -> TestClient:
    return TestClient(site_page_app(pages))


@pytest.fixture
def language_data(monkeypatch) -> None:
    """The language names and counts Solr would return, without querying it."""

    async def get_counts(solr_type, ebook_access=None):
        return EBOOK_COUNTS if solr_type == "edition" else COUNTS

    monkeypatch.setattr(languages_code, "get_all_language_counts", get_counts)
    monkeypatch.setattr(languages_code, "get_language_name", lambda key, user_lang: NAMES[key])


def test_page_lists_languages_by_work_count(client, language_data):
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


def test_page_sorts_by_name_in_the_request_language(client, language_data):
    response = client.get("/languages?sort=name")

    assert response.status_code == 200
    html = response.text
    assert html.index('href="/languages/eng"') < html.index('href="/languages/fre"') < html.index('href="/languages/spa"')
    assert 'value="name"' in html


@pytest.mark.parametrize("sort", ["bogus", ""])
def test_page_unknown_sort_falls_back_to_the_default(client, language_data, sort):
    response = client.get(f"/languages?sort={sort}")

    assert response.status_code == 200
    html = response.text
    assert html.index('href="/languages/fre"') < html.index('href="/languages/eng"') < html.index('href="/languages/spa"')
    assert 'value="count"' in html


def test_page_repeated_sort_keeps_the_last_value(client, language_data):
    response = client.get("/languages?sort=name&sort=count")

    assert response.status_code == 200
    assert 'value="count"' in response.text


def test_concurrent_requests_each_get_only_their_own_sort_links(site_page_app, webpy_leftovers, fetch_concurrently, language_data):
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


def test_webpy_handler_renders_the_fastapi_body(mock_site, request_context_fixture, language_data):
    """Until web.py's handler is retired, both servers render the same page body."""
    request_context_fixture(lang="en")
    query = "sort=name"
    # Set on web.ctx directly: the mock_site fixture clears web.ctx after the test.
    web.ctx.path = "/languages"
    web.ctx.env = {"QUERY_STRING": query, "REQUEST_METHOD": "GET"}
    web.ctx.lang = "en"

    result = languages_code.index().GET()

    assert str(result.title) == "Languages"  # web.py's layout reads the title from here
    webpy_body = str(result)
    expected = render_jinja_template(
        "languages/index.html.jinja",
        languages=async_bridge.run(languages_code.get_top_languages(500, user_lang="en", sort="name")),
        sort_menu=SortMenu.build("name", path="/languages", params={"sort": "name"}, scheme="languages", default_sort="count"),
        commify=commify,
    )
    assert webpy_body == expected
    assert 'href="/languages/eng">English</a>' in webpy_body
    assert 'href="/search?q=language:fre">1,200 works</a>' in webpy_body
