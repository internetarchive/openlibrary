"""`/search/lists` HTML page on FastAPI.

It renders `search/lists.html.jinja`. The shell around the page is tested in
`test_site_page.py` and the JSON API in `test_search.py`; these test the page's
own body.
"""

from contextlib import ExitStack
from html import unescape
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from infogami.utils import macro
from openlibrary.core.lists.model import ListPreview
from openlibrary.fastapi import search
from openlibrary.fastapi.search import pages
from openlibrary.plugins.worksearch.code import SearchResponse


@pytest.fixture
def client(site_page_app) -> TestClient:
    # The page renders Templetor macros (pagination, loading indicator); make them available.
    macro.diskmacros.load_templates("openlibrary/macros")
    return TestClient(site_page_app(pages))


class FakeList:
    """A list that only knows how to preview itself (see `List.card`)."""

    def __init__(self, key: str, name: str):
        self.key = key
        self.name = name

    def card(self, current_user_key: str | None = None) -> ListPreview:
        return ListPreview(
            key=self.key,
            name=self.name,
            cover_url="/static/images/icons/avatar_book-sm.png",
            owner_key="/people/jane",
            owner_name="Jane",
            is_owner=current_user_key == "/people/jane",
            item_count=2,
            modified="2 days ago",
            description_html="<p>About <em>dogs</em></p>",
        )


def _solr_response(*keys, error: str = "", num_found: int | None = None) -> SearchResponse:
    docs = [{"key": key} for key in keys]
    return SearchResponse(
        facet_counts={},
        sort="",
        docs=docs,
        num_found=num_found if num_found is not None else len(docs),
        solr_select="",
        raw_resp={"response": {"start": 0}},
        error=error,
    )


def patched_search(stack: ExitStack, response: SearchResponse, lists: list | None = None) -> MagicMock:
    """Patch solr and the request-scoped site that resolves the list docs."""
    current_site = MagicMock()
    current_site.get_many.return_value = lists if lists is not None else []
    solr_mock = stack.enter_context(patch("openlibrary.fastapi.search.run_solr_query_async", autospec=True))
    site_mock = stack.enter_context(patch("openlibrary.fastapi.search.site"))
    solr_mock.return_value = response
    site_mock.get.return_value = current_site
    return current_site


def test_lists_page_without_query(client):
    with ExitStack() as stack:
        patched_search(stack, _solr_response())
        response = client.get("/search/lists")

    assert response.status_code == 200
    html = response.text
    assert "<title>List search | Open Library</title>" in html
    assert 'action="/search/lists"' in html
    # The search tabs
    assert 'data-ol-link-track="SearchNav|SearchLists"' in html
    # Without a query only the type menu shows: no results, sort or pagination
    assert html.count('class="sort-options"') == 1
    assert 'label="Type"' in html
    assert "listResults" not in html
    assert "ol-pagination-wrapper" not in html


def test_lists_page_browses_a_type_without_query(client):
    with ExitStack() as stack:
        patched_search(
            stack,
            _solr_response("/series/OL1L", "/series/OL2L", num_found=2),
            lists=[FakeList("/series/OL1L", "Oz"), FakeList("/series/OL2L", "Narnia")],
        )
        solr_mock = search.run_solr_query_async
        response = client.get("/search/lists?type=series")

    assert response.status_code == 200
    assert solr_mock.call_args.args[1] == {"q": "*:*", "type": "series"}
    html = response.text
    assert html.count('class="searchResultItem"') == 2
    assert html.count('class="sort-options"') == 2
    # The search box stays empty rather than showing the match-all query
    assert "*:*" not in html


def test_lists_page_title_leads_with_the_query(client):
    with ExitStack() as stack:
        patched_search(stack, _solr_response())
        response = client.get("/search/lists?q=pokemon+%3Cstuff%3E")

    assert response.status_code == 200
    assert "<title>pokemon &lt;stuff&gt; - List search | Open Library</title>" in response.text


def test_lists_page_results(client):
    with ExitStack() as stack:
        current_site = patched_search(
            stack,
            _solr_response("/people/jane/lists/OL1L", "/people/jane/lists/OL2L", num_found=45),
            lists=[FakeList("/people/jane/lists/OL1L", "Dogs"), FakeList("/people/jane/lists/OL2L", "More dogs")],
        )
        response = client.get("/search/lists?q=dogs")

    assert response.status_code == 200
    html = response.text
    assert "search-results-stats" in html
    assert "1 hit" not in html  # 45 found, so the plural form
    assert 'id="listResults"' in html
    assert html.count('class="searchResultItem"') == 2  # one preview per list doc
    assert "Dogs" in html
    # The owner's byline, and the list's size and last-modified date
    assert 'by <a href="/people/jane">Jane</a>' in " ".join(html.split())
    assert "2 items" in html
    assert "Last modified 2 days ago" in html
    assert "<p>About <em>dogs</em></p>" in html
    # One page per 20 results
    assert 'total-pages="3"' in html
    assert 'current-page="1"' in html
    current_site.get_many.assert_called_once_with(["/people/jane/lists/OL1L", "/people/jane/lists/OL2L"])


def test_lists_page_respects_page_param(client):
    with ExitStack() as stack:
        patched_search(stack, _solr_response(num_found=45))
        response = client.get("/search/lists?q=dogs&page=3")

    assert response.status_code == 200
    assert 'current-page="3"' in response.text


def test_lists_page_clamps_page_below_one(client):
    with ExitStack() as stack:
        patched_search(stack, _solr_response(num_found=45))
        response = client.get("/search/lists?q=dogs&page=-3")

    assert response.status_code == 200
    assert 'current-page="1"' in response.text


def test_lists_page_rejects_a_non_numeric_page(client):
    # FastAPI validates it: a clean 422, not a 500.
    response = client.get("/search/lists?q=dogs&page=abc")

    assert response.status_code == 422


def test_lists_page_no_results(client):
    with ExitStack() as stack:
        patched_search(stack, _solr_response())
        response = client.get("/search/lists?q=zzzzz")

    assert response.status_code == 200
    html = response.text
    assert "No <strong>lists</strong> directly matched your search" in html
    # The Search Inside matches suggestion with its query carried over
    assert 'data-query="zzzzz"' in html
    assert "listResults" not in html


def test_lists_page_solr_error(client):
    """Solr's error is a mapping; the page shows its msg and hides the trace."""
    with ExitStack() as stack:
        patched_search(stack, SearchResponse.from_solr_result({"error": {"msg": "first problem\nsecond problem", "trace": "at org.apache.solr"}}, "", "", 0.0))
        response = client.get("/search/lists?q=broken")

    assert response.status_code == 200
    html = response.text
    assert "first problem" in html
    assert "second problem" in html
    assert "org.apache.solr" not in html
    assert "listResults" not in html


def test_lists_page_is_unavailable_when_solr_times_out(client):
    """A timeout has no error message, so the page must not report an empty result."""
    with ExitStack() as stack:
        patched_search(stack, SearchResponse.from_solr_result(None, "", "", 0.0))
        response = client.get("/search/lists?q=broken")

    assert response.status_code == 503
    assert "directly matched your search" not in response.text


def test_lists_page_escapes_query(client):
    with ExitStack() as stack:
        patched_search(stack, _solr_response())
        response = client.get("/search/lists?q=%22%3E%3Cscript%3E")

    assert response.status_code == 200
    # The query is escaped inside the attribute (the shell's own <script> tags are unrelated)
    assert 'data-query="&#34;&gt;&lt;script&gt;"' in response.text
    assert 'data-query="\\"><' not in response.text


def test_lists_page_menus_default_to_relevance_and_all_types(client):
    with ExitStack() as stack:
        patched_search(stack, _solr_response(num_found=45))
        solr_mock = search.run_solr_query_async
        response = client.get("/search/lists?q=dogs")

    assert solr_mock.call_args.args[1] == {"q": "dogs", "type": "all"}
    assert solr_mock.call_args.kwargs["sort"] == ""
    html = unescape(response.text)
    assert html.count('class="sort-options"') == 2
    assert 'label="Type"' in html
    assert 'value="all"' in html
    assert 'value="relevance"' in html
    assert '"url": "/search/lists?q=dogs&sort=last_modified"' in html
    assert '"url": "/search/lists?q=dogs&type=series"' in html
    # Nothing non-default for the search form to carry over
    assert 'type="hidden"' not in html


def test_lists_page_forwards_sort_and_type(client):
    with ExitStack() as stack:
        patched_search(stack, _solr_response(num_found=45))
        solr_mock = search.run_solr_query_async
        response = client.get("/search/lists?q=dogs&sort=last_modified&type=series")

    assert response.status_code == 200
    assert solr_mock.call_args.args[1] == {"q": "dogs", "type": "series"}
    assert solr_mock.call_args.kwargs["sort"] == "last_modified"
    html = unescape(response.text)
    assert 'value="series"' in html
    assert 'value="last_modified"' in html
    # Switching type keeps the sort
    assert '"url": "/search/lists?q=dogs&sort=last_modified&type=community_list"' in html
    # A new query from the search form keeps both
    assert '<input type="hidden" name="type" value="series">' in html
    assert '<input type="hidden" name="sort" value="last_modified">' in html


def test_lists_page_offers_type_menu_without_hits(client):
    with ExitStack() as stack:
        patched_search(stack, _solr_response())
        response = client.get("/search/lists?q=dogs&type=series")

    html = response.text
    assert "No <strong>lists</strong> directly matched your search" in html
    # The type can still be changed back, but there's nothing to sort
    assert html.count('class="sort-options"') == 1
    assert 'label="Type"' in html


@pytest.mark.parametrize("query", ["type=bogus", "sort=bogus"])
def test_lists_page_rejects_unknown_type_or_sort(client, query):
    response = client.get(f"/search/lists?q=dogs&{query}")

    assert response.status_code == 422
