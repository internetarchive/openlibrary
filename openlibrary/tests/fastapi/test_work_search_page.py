"""`/search` HTML page on FastAPI.

The shell around the page (user, flash messages, language) is tested in ``test_site_page.py``;
these test the page's own body, its inputs and its redirects.
"""

from contextlib import ExitStack
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qsl, urlsplit

import pytest
import web
from fastapi.testclient import TestClient

from infogami.utils import macro
from openlibrary.core.shell.user import ShellUser
from openlibrary.fastapi.shared.site_page import get_shell_user
from openlibrary.fastapi.status import SearchStatus
from openlibrary.fastapi.work_search import pages
from openlibrary.plugins.worksearch import code as worksearch_code
from openlibrary.plugins.worksearch.code import SearchResponse, search_q_list
from openlibrary.plugins.worksearch.results import SearchResultRow, build_search_result_row
from openlibrary.plugins.worksearch.subjects import SUBJECTS
from openlibrary.solr.query_utils import query_dict_to_str
from openlibrary.utils.request_context import site as site_context


@pytest.fixture
def client(site_page_app) -> TestClient:
    return TestClient(site_page_app(pages))


def _client_as(site_page_app, *, is_librarian: bool = False, is_super_librarian: bool = False) -> TestClient:
    """A client whose request is logged in at that level, as the shell would load the user."""
    app = site_page_app(pages)
    app.dependency_overrides[get_shell_user] = lambda: ShellUser(
        key="/people/test",
        created=None,
        ia_id=None,
        is_librarian=is_librarian,
        is_super_librarian=is_super_librarian,
        open_merges_count=0,
    )
    return TestClient(app)


def _work(key: str = "/works/OL1W") -> web.storage:
    return web.storage(key=key, title="Book", ia=[], subject=[], editions=[])


def _response(*docs, num_found: int | None = None, facet_counts=None, sort: str = "", error=None, time=None, highlighting=None) -> SearchResponse:
    return SearchResponse(
        facet_counts=facet_counts,
        sort=sort,
        docs=list(docs),
        num_found=len(docs) if num_found is None else num_found,
        solr_select="http://solr/select",
        error=error,
        time=time,
        highlighting=highlighting,
    )


def _row(key: str) -> SearchResultRow:
    """A real row with no call to action, titled ROW."""
    return build_search_result_row(web.storage(key=key, title="ROW"), user=None, cta=False)


def patched_search(stack: ExitStack, response: SearchResponse, works=None, readable_count: int | None = 0):
    """Patch the Solr call and the row builder; the builder has its own test."""
    solr = stack.enter_context(patch("openlibrary.fastapi.work_search._run_work_search_async", new_callable=AsyncMock))
    solr.return_value = (response, works if works is not None else [_work(doc["key"]) for doc in response.docs], readable_count)
    stack.enter_context(patch("openlibrary.fastapi.work_search.get_reading_states_async", new_callable=AsyncMock, return_value={}))
    rows = stack.enter_context(patch.object(worksearch_code, "build_search_rows", autospec=True))
    rows.return_value = [_row(doc["key"]) for doc in response.docs]
    return solr, rows


@pytest.mark.parametrize(
    ("url", "location"),
    [
        # q2 is folded into q and dropped, keeping active facet filters
        ("/search?q=tolkien&q2=lotr", "/search?q=lotr+tolkien"),
        ("/search?q=tolkien&q2=lotr&language=eng&language=fre", "/search?language=eng&language=fre&q=lotr+tolkien"),
        # the full-text checkbox sends the query to Search Inside
        ("/search?q=rabbit&search-fulltext=on", "/search/inside?q=rabbit"),
        # whitespace and empty values are cleaned out
        ("/search?q=%20tolkien%20", "/search?q=tolkien"),
        ("/search?q=tolkien&foo=", "/search?q=tolkien"),
        ("/search?q=", "/search"),
        # the plural aliases are renamed
        ("/search?authors=twain", "/search?author=twain"),
        ("/search?publishers=Penguin", "/search?publisher=Penguin"),
        # a query that is just an OLID goes to the record
        ("/search?q=OL12345W", "/works/OL12345W"),
        ("/search?q=OL12345A", "/authors/OL12345A"),
    ],
)
def test_search_redirects(client, url, location):
    response = client.get(url, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == location


@pytest.mark.parametrize("url", ["/search?isbn=9780262033848", "/search?wisbn=9780262033848", "/search?q=isbn:9780262033848"])
def test_isbn_redirects_to_the_edition(client, url):
    with patch.object(worksearch_code, "Edition") as edition:
        edition.from_isbn.return_value = web.storage(key="/books/OL1M")
        response = client.get(url, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/books/OL1M"


def test_empty_search_renders_the_form(client):
    response = client.get("/search")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    html = response.text
    assert "<title>search | Open Library</title>" in html
    assert 'action="/search"' in html
    assert 'id="search-filter-row"' in html
    assert 'class="search-page' in html  # bodyclass


def test_query_reaches_solr(client):
    with ExitStack() as stack:
        solr, _ = patched_search(stack, _response(_work(), num_found=1))
        client.get("/search?q=tolkien&page=2&sort=old&subject_facet=fantasy&foo=bar")

    (param,) = solr.call_args.args
    assert param == {"q": "tolkien", "page": "2", "sort": "old", "subject_facet": ["fantasy"]}
    assert solr.call_args.kwargs == {"rows": 20, "page": 2, "sort": "old", "solr_internals_params": None}


def test_internal_scope_combined_with_user_query_reaches_solr(client):
    with ExitStack() as stack:
        solr, _ = patched_search(stack, _response(_work(), num_found=1))
        client.get("/search?q=dragons&internal_q=subject_key%3Afantasy+readinglog_count%3A%5B4+TO+%2A%5D")

    (param,) = solr.call_args.args
    assert param == {"q": "dragons", "internal_q": "subject_key:fantasy readinglog_count:[4 TO *]"}


def test_internal_scope_alone_reaches_solr(client):
    with ExitStack() as stack:
        solr, _ = patched_search(stack, _response(_work(), num_found=1))
        client.get("/search?internal_q=subject_key%3Afantasy+readinglog_count%3A%5B4+TO+%2A%5D&sort=trending&has_fulltext=true")

    (param,) = solr.call_args.args
    assert param["internal_q"] == "subject_key:fantasy readinglog_count:[4 TO *]"
    assert param["sort"] == "trending"
    assert param["has_fulltext"] == "true"
    assert "q" not in param


def test_only_has_fulltext_clears_the_query(client):
    with ExitStack() as stack:
        solr, _ = patched_search(stack, _response())
        response = client.get("/search?has_fulltext=true")

    assert response.status_code == 200
    solr.assert_not_called()


def test_results_page(client):
    facets = {"language": [("eng", "English", 3)], "subject_facet": [("fantasy", "Fantasy", 2)]}
    with ExitStack() as stack:
        _, rows = patched_search(
            stack,
            _response(_work("/works/OL1W"), _work("/works/OL2W"), num_found=45, facet_counts=facets, sort="relevance"),
            readable_count=12,
        )
        response = client.get("/search?q=tolkien&page=2")

    assert response.status_code == 200
    html = response.text
    assert rows.call_count == 1
    assert html.count('class="results">ROW</a>') == 2
    assert 'class="list-books"' in html
    assert "21 - 22 of 45 results" in html
    assert 'id="searchFacets"' in html
    assert 'sublabel="12"' in html
    assert "<ol-pagination" in html
    assert 'total-pages="3"' in html
    assert "selected-search-facets" in html


def test_grid_layout(client):
    with ExitStack() as stack:
        patched_search(stack, _response(_work(), num_found=1))
        html = client.get("/search?q=tolkien&layout=grid").text
    assert 'class="list-books list-books--grid"' in html


def test_layout_cookie_is_remembered(client):
    client.cookies.set("LBL", "grid")
    with ExitStack() as stack:
        patched_search(stack, _response(_work(), num_found=1))
        html = client.get("/search?q=tolkien").text
    assert 'class="list-books list-books--grid"' in html


def test_chip_links_keep_the_filters_and_drop_the_page(client):
    with ExitStack() as stack:
        patched_search(stack, _response(_work(), num_found=5, facet_counts={"subject_facet": [("fantasy", "Fantasy", 5)]}))
        html = client.get("/search?q=tolkien&subject_facet=fantasy&page=2").text

    chips = html.split('class="selected-search-facets"', 1)[1].split("</div>", 1)[0]
    # Clearing the chip keeps q and drops page, as changequery does.
    assert 'href="/search?q=tolkien"' in chips
    assert "page=2" not in chips


def test_librarian_sees_the_dashboard_and_solr_editions_checkbox(site_page_app):
    with ExitStack() as stack:
        patched_search(stack, _response())
        html = _client_as(site_page_app, is_librarian=True).get("/search").text

    assert "Data quality table" in html
    assert "Solr Editions" in html


@pytest.mark.parametrize(("is_librarian", "shown"), [(True, True), (False, False)])
def test_only_librarians_see_that_search_is_behind(site_page_app, monkeypatch, is_librarian, shown):
    when = datetime(2026, 12, 9, 7, 13, tzinfo=UTC)
    behind = SearchStatus(state="behind", up_to_date_through=when, transactions_left=250, updater_last_seen=when)
    monkeypatch.setattr("openlibrary.fastapi.work_search.search_status", AsyncMock(return_value=behind))
    with ExitStack() as stack:
        patched_search(stack, _response(_work(), num_found=1))
        html = _client_as(site_page_app, is_librarian=is_librarian).get("/search?q=tolkien").text

    assert ('<ol-search-status variant="notice" state="behind"' in html) == shown


def test_admin_debug_blocks(site_page_app):
    admin = MagicMock()
    admin.is_admin.return_value = True
    with ExitStack() as stack:
        stack.enter_context(patch("openlibrary.fastapi.work_search.get_current_user", return_value=admin))
        patched_search(stack, _response(_work(), num_found=1, time=1.25))
        html = _client_as(site_page_app, is_librarian=True, is_super_librarian=True).get("/search?q=tolkien&debug=1").text

    assert "adminTiming" in html
    assert "Searching solr took 1.25 seconds" in html

    with ExitStack() as stack:
        stack.enter_context(patch("openlibrary.fastapi.work_search.get_current_user", return_value=admin))
        patched_search(stack, _response(error="Unable to connect to search engine."))
        error_html = _client_as(site_page_app, is_librarian=True, is_super_librarian=True).get("/search?q=tolkien&debug=1").text

    assert "Unable to connect to search engine." in error_html


def test_page_number_falls_back_to_the_first_page(client):
    with ExitStack() as stack:
        solr, _ = patched_search(stack, _response(_work(), num_found=1))
        response = client.get("/search?q=tolkien&page=abc")
    assert response.status_code == 200
    assert solr.call_args.kwargs["page"] == 1


def test_concurrent_requests_each_get_only_their_own_page(site_page_app, webpy_leftovers, fetch_concurrently):
    n = 8
    with patch("openlibrary.fastapi.work_search._run_work_search_async", new_callable=AsyncMock, return_value=(_response(), [], None)):
        responses = fetch_concurrently(site_page_app(pages), [(f"/search?q=query-{i}", {}) for i in range(n)])
    for i, response in enumerate(responses):
        html = response.text
        assert response.status_code == 200
        assert webpy_leftovers not in html
        assert f'value="query-{i}"' in html
        assert not any(f'value="query-{j}"' in html for j in range(n) if j != i)


def test_search_q_list_fielded_terms():
    assert search_q_list({"q": " LOTR ", "title": " Rings ", "author": "Tolkien", "page": "2"}) == [
        "LOTR",
        "title:Rings",
        "author:Tolkien",
    ]


def test_search_q_list_ignores_internal_q():
    assert search_q_list({"q": "tolkien", "internal_q": "subject_key:fantasy language:eng"}) == ["tolkien"]


def test_legacy_browse_q_redirects_to_internal_q(client):
    response = client.get(
        "/search?q=trending_score_hourly_sum%3A%5B1+TO+%2A%5D+readinglog_count%3A%5B4+TO+%2A%5D+language%3Aeng&sort=trending",
        follow_redirects=False,
    )
    assert response.status_code == 303
    location = response.headers["location"]
    parsed = dict(parse_qsl(urlsplit(location).query))
    assert parsed["internal_q"] == "trending_score_hourly_sum:[1 TO *] readinglog_count:[4 TO *] language:eng"
    assert "q" not in parsed
    assert parsed["sort"] == "trending"


def test_legacy_browse_scope_preserved_when_internal_q_invalid(client):
    response = client.get(
        "/search?q=subject_key%3Aopen_library_staff_picks&internal_q=INVALID",
        follow_redirects=False,
    )
    assert response.status_code == 303
    parsed = dict(parse_qsl(urlsplit(response.headers["location"]).query))
    assert parsed.get("internal_q") == "subject_key:open_library_staff_picks"
    assert "q" not in parsed


def test_legacy_collection_search_splits_scope_and_user_text(client):
    response = client.get(
        "/search?q=subject_key%3Afantasy+language%3Aeng&q2=tolkien",
        follow_redirects=False,
    )
    assert response.status_code == 303
    parsed = dict(parse_qsl(urlsplit(response.headers["location"]).query))
    assert parsed["q"] == "tolkien"
    assert parsed["internal_q"] == "subject_key:fantasy language:eng"
    assert "q2" not in parsed


def test_invalid_internal_q_is_dropped(client):
    response = client.get(
        "/search?q=dragons&internal_q=foo+OR+bar",
        follow_redirects=False,
    )
    assert response.status_code == 303
    parsed = dict(parse_qsl(urlsplit(response.headers["location"]).query))
    assert parsed.get("q") == "dragons"
    assert "internal_q" not in parsed


def test_user_fielded_query_not_migrated_to_internal_q(client):
    with ExitStack() as stack:
        solr, _ = patched_search(stack, _response(_work(), num_found=1))
        response = client.get("/search?q=ddc%3A813")

    assert response.status_code == 200
    (param,) = solr.call_args.args
    assert param == {"q": "ddc:813"}


def test_user_single_field_browse_field_not_migrated(client):
    with ExitStack() as stack:
        solr, _ = patched_search(stack, _response(_work(), num_found=1))
        response = client.get("/search?q=first_publish_year%3A2020")

    assert response.status_code == 200
    (param,) = solr.call_args.args
    assert param == {"q": "first_publish_year:2020"}


def test_user_fielded_query_with_q2_not_migrated_to_internal_q(client):
    response = client.get(
        "/search?q=ddc%3A813+AND+language%3Aeng&q2=tolkien",
        follow_redirects=False,
    )
    assert response.status_code == 303
    parsed = dict(parse_qsl(urlsplit(response.headers["location"]).query))
    # No internal scope detected: ordinary merge, no internal_q.
    assert parsed.get("q") == "tolkien ddc:813 AND language:eng"
    assert "internal_q" not in parsed
    assert "q2" not in parsed


@pytest.mark.parametrize(
    ("subject_name", "path"),
    [
        ("subject", "fantasy"),
        ("person", "jane_austen"),
        ("place", "new_york"),
        ("time", "20th_century"),
    ],
)
def test_subject_scope_internal_q_is_valid_and_reaches_solr(client, subject_name, path):
    # Prevents person/place/time subject-page scopes (person_key/place_key/time_key)
    # from being dropped by validate_internal_q() when passed as internal_q.

    engine = next(e for e in SUBJECTS if e.name == subject_name)
    scope = query_dict_to_str({engine.facet_key: engine.normalize_key(path)}, phrase=True)

    assert worksearch_code.validate_internal_q(scope) == scope

    with ExitStack() as stack:
        solr, _ = patched_search(stack, _response(_work(), num_found=1))
        response = client.get("/search", params={"internal_q": scope})

    assert response.status_code == 200
    (param,) = solr.call_args.args
    assert param["internal_q"] == scope
    solr_params, _ = worksearch_code._prepare_solr_query_params(
        worksearch_code.WorkSearchScheme(),
        param,
    )
    q = next(v for k, v in solr_params if k == "userWorkQuery")
    assert scope in q


def test_fielded_user_q_with_q2_not_treated_as_internal_scope(client):
    response = client.get(
        "/search?q=subject_key%3Afantasy+AND+title%3Atolkien&q2=asimov",
        follow_redirects=False,
    )
    assert response.status_code == 303
    parsed = dict(parse_qsl(urlsplit(response.headers["location"]).query))
    assert "internal_q" not in parsed
    assert "q2" not in parsed
    assert parsed.get("q") == "asimov subject_key:fantasy AND title:tolkien"


def test_invalid_internal_q_removed_before_q2_redirect(client):
    response = client.get(
        "/search?q=tolkien&q2=lotr&internal_q=INVALID",
        follow_redirects=False,
    )
    assert response.status_code == 303
    parsed = dict(parse_qsl(urlsplit(response.headers["location"]).query))
    assert parsed.get("q") == "lotr tolkien"
    assert "internal_q" not in parsed
    assert "q2" not in parsed


def test_q2_with_invalid_internal_q_and_no_q_not_stranded(client):
    response = client.get(
        "/search?q2=tolkien&internal_q=INVALID",
        follow_redirects=False,
    )
    assert response.status_code == 303
    parsed = dict(parse_qsl(urlsplit(response.headers["location"]).query))
    assert parsed.get("q") == "tolkien"
    assert "internal_q" not in parsed
    assert "q2" not in parsed


def test_q2_alone_promoted_to_q(client):
    response = client.get("/search?q2=tolkien", follow_redirects=False)
    assert response.status_code == 303
    parsed = dict(parse_qsl(urlsplit(response.headers["location"]).query))
    assert parsed.get("q") == "tolkien"
    assert "q2" not in parsed


def test_q2_with_valid_internal_q_preserves_user_q(client):
    response = client.get(
        "/search?q=tolkien&q2=lotr&internal_q=subject_key%3Afantasy",
        follow_redirects=False,
    )
    assert response.status_code == 303
    parsed = dict(parse_qsl(urlsplit(response.headers["location"]).query))
    assert parsed.get("q") == "lotr tolkien"
    assert parsed.get("internal_q") == "subject_key:fantasy"
    assert "q2" not in parsed


def test_legacy_fielded_user_query_is_not_migrated(client):
    with ExitStack() as stack:
        solr, _ = patched_search(stack, _response(_work(), num_found=1))
        response = client.get(
            "/search?q=ddc%3A813+AND+language%3Aeng",
            follow_redirects=False,
        )

    assert response.status_code == 200

    (param,) = solr.call_args.args
    assert param["q"] == "ddc:813 AND language:eng"
    assert "internal_q" not in param


def test_internal_q_escapes_regex_delimiters(client):
    with ExitStack() as stack:
        solr, _ = patched_search(stack, _response())
        response = client.get("/search?internal_q=subject%3A%2Fx%2F")

    assert response.status_code != 500
    (param,) = solr.call_args.args
    # Validated once (canonical/unescaped) at the request boundary.
    assert param["internal_q"] == "subject:/x/"
    params, _ = worksearch_code._prepare_solr_query_params(
        worksearch_code.WorkSearchScheme(),
        param,
    )
    q = next(v for k, v in params if k == "userWorkQuery")
    # Escaped once for the Solr query.
    assert q == r"subject:\/x\/"


def test_internal_q_unbalanced_slash_does_not_raise(client):
    with ExitStack() as stack:
        solr, _ = patched_search(stack, _response())
        response = client.get("/search?internal_q=subject%3A%2Fx")

    assert response.status_code != 500
    (param,) = solr.call_args.args
    assert param["internal_q"] == "subject:/x"
    params, _ = worksearch_code._prepare_solr_query_params(
        worksearch_code.WorkSearchScheme(),
        param,
    )
    q = next(v for k, v in params if k == "userWorkQuery")
    assert q == r"subject:\/x"


@pytest.mark.usefixtures("render_template", "webpy_leftovers")
def test_results_page_renders_real_work_row_without_reading_web_ctx(client, monkeypatch):
    macro.load_macros("openlibrary", lazy=True)
    monkeypatch.setattr("openlibrary.plugins.worksearch.results.get_language_name", lambda key, lang: f"{key}:{lang}")
    work = web.storage(key="/works/OL1W", title="The Hobbit", ia=["hobbit00"], subject=[], editions=[], languages=["eng"])
    with (
        patch("openlibrary.fastapi.work_search._run_work_search_async", new_callable=AsyncMock, return_value=(_response(work, num_found=1), [work], 0)),
        patch("openlibrary.fastapi.work_search.get_reading_states_async", new_callable=AsyncMock, return_value={}),
    ):
        first = client.get("/search?q=hobbit").text
        second = client.get("/search?q=hobbit").text

    assert "/languages/eng:en" in first
    assert "/languages/eng:fr" not in first
    assert first.count('id="bookPreview"') == 1
    assert second.count('id="bookPreview"') == 1
    macro.diskmacros.clear()


def test_build_search_rows_passes_the_page_state_to_the_row_builder(monkeypatch, request_context_fixture):
    """Every row gets the reader the route loaded, so rendering never asks infobase for it."""
    request_context_fixture(lang="en")
    site_context.set(SimpleNamespace(get_user=lambda: pytest.fail("rendering looked the reader up")))
    reader = object()
    doc = {"key": "/works/OL1W", "subject": ["content_warning:violence"]}
    calls = []

    def build(work, **kwargs):
        calls.append((work, kwargs))
        return work

    monkeypatch.setattr(worksearch_code, "build_search_result_row", build)
    rows = worksearch_code.build_search_rows(
        works=[web.storage(key="/works/OL1W")],
        search_response=_response(doc, num_found=1, highlighting={"/works/OL1W": {"title": ["<em>x</em>"]}}),
        layout="grid",
        show_librarian_extras=False,
        reading_states={},
        user=reader,
        debug=True,
    )

    assert [row.key for row in rows] == ["/works/OL1W"]
    (work, kwargs) = calls[0]
    assert work.key == "/works/OL1W"
    assert kwargs["blur"] is True
    assert kwargs["layout"] == "grid"
    assert kwargs["highlighting"] == {"title": ["<em>x</em>"]}
    assert kwargs["debug"] is True
    assert kwargs["seq_index"] == 0
    assert kwargs["user"] is reader
