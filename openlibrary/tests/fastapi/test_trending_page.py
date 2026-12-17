"""`/trending/{period}`: the page body, and the web.py handler that renders it."""

import datetime as dt

import pytest
import web
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from infogami.utils import macro
from infogami.utils.context import context
from openlibrary.fastapi import trending as trending_module
from openlibrary.fastapi.trending import pages
from openlibrary.utils.request_context import RequestContextVars, rendered_keys, req_context
from openlibrary.views.loanstats import TRENDING_VIEWS, activity_stream

NOW_ENTRY = {
    "work_id": 1,
    "bookshelf_id": 1,
    "created": dt.datetime(2026, 12, 1, 12),
    "work": web.storage(key="/works/OL1W", title="Logged Now", availability={"status": "open"}),
}
CHARTED_ENTRY = {
    "work_id": 2,
    "rank": 5,
    "cnt": 3,
    "delta": 2,
    "streak": 4,
    "work": web.storage(key="/works/OL2W", title="Logged Charted", availability={"status": "borrowable"}),
}
RISING_ENTRY = {"work_id": 3, "work": web.storage(key="/works/OL3W", title="Rising Fast", edition_count=7, first_publish_year=1990)}


@pytest.fixture
def row_builder(monkeypatch):
    """Record each row's build call, and build the real row without the lending lookups."""
    calls = []
    real = trending_module.build_search_result_row

    def build(work, **kwargs):
        calls.append((work, kwargs))
        return real(work, **{**kwargs, "cta": False})

    monkeypatch.setattr(trending_module, "build_search_result_row", build)
    return calls


def fresh(entry):
    """The row builder writes onto its work, so every fetch gets its own copy."""
    return dict(entry, work=web.storage(entry["work"]))


@pytest.fixture
def trending_data(monkeypatch):
    monkeypatch.setattr(trending_module, "cached_get_trending_now", lambda limit, page: [fresh(NOW_ENTRY)])
    monkeypatch.setattr(trending_module, "cached_rising_work_ids", lambda limit, page: [fresh(RISING_ENTRY)])
    monkeypatch.setattr(trending_module, "chart_for", lambda period: [fresh(CHARTED_ENTRY) for _ in range(45)])
    monkeypatch.setattr(trending_module.Bookshelves, "add_solr_works", lambda books: None)
    monkeypatch.setattr(trending_module, "get_reading_states", lambda user, docs: {})
    monkeypatch.setattr(trending_module, "datestr", lambda when: "3 days ago")


@pytest.fixture(autouse=True)
def request_context():
    macro.load_macros("openlibrary", lazy=True)  # the tabs' icons
    # Every render reads the request's language; these tests call the renderer directly.
    req_context.set(RequestContextVars(None, "test", "en", True, False))


@pytest.fixture
def webpy_context(monkeypatch):
    monkeypatch.delitem(context, "cssfile", raising=False)
    web.ctx.path = "/trending/now"
    web.ctx.env = web.ctx.environ = web.storage(REQUEST_METHOD="GET", QUERY_STRING="")
    web.ctx.headers = []
    web.ctx.home = web.ctx.realhome = "http://localhost"
    monkeypatch.setattr("openlibrary.accounts.get_current_user", lambda: None)


def current_tab(html):
    [tab] = BeautifulSoup(html, "lxml").select('.trending-tabs a[aria-current="page"]')
    return tab.get_text(strip=True)


def test_live_says_who_shelved_what_and_has_no_ranks(row_builder, trending_data):
    body = trending_module.render_trending("now", 1, None)

    assert current_tab(body) == "Live"
    assert "Logged Now" in body
    assert "Someone marked as Want to Read 3 days ago" in body
    assert "sri__rank" not in body
    assert "trending-periods" not in body


def test_a_charted_book_shows_its_rank_move_count_and_streak(row_builder, trending_data):
    body = trending_module.render_trending("weekly", 1, None)
    [row, *_] = BeautifulSoup(body, "lxml").select(".searchResultItem")

    assert current_tab(body) == "Most Shelved"
    assert row.select_one(".sri__rank").text == "#5"
    assert row.select_one(".trending-chart-row__move--up").text.split() == ["Up", "2"]
    assert row.select_one(".trending-chart-row__count").text == "Logged 3 times This Week"
    assert row.select_one(".trending-chart-row__streak").text == "4 weeks on the list"


@pytest.mark.parametrize(
    ("delta", "modifier", "text"),
    [(None, "new", ["New"]), (-3, "down", ["Down", "3"]), (0, "flat", ["No", "change"])],
)
def test_a_move_can_be_new_down_or_flat(row_builder, trending_data, monkeypatch, delta, modifier, text):
    monkeypatch.setattr(trending_module, "chart_for", lambda period: [fresh(CHARTED_ENTRY | {"delta": delta, "streak": 1})])
    soup = BeautifulSoup(trending_module.render_trending("daily", 1, None), "lxml")

    assert soup.select_one(f".trending-chart-row__move--{modifier}").text.split() == text
    assert soup.select_one(".trending-chart-row__streak") is None


def test_breakouts_rows_read_in_weeks(row_builder, trending_data):
    body = trending_module.render_trending("breakouts", 1, None)

    assert current_tab(body) == "Breakouts"
    assert "Logged 3 times This Week" in body
    assert "trending-periods" not in body


def test_all_time_has_no_moves_and_notes_when_the_data_starts(row_builder, trending_data, monkeypatch):
    monkeypatch.setattr(trending_module, "chart_for", lambda period: [fresh(CHARTED_ENTRY | {"delta": None, "streak": 1})])
    body = trending_module.render_trending("forever", 1, None)

    assert "Earliest trending data is from October 2017" in body
    assert "Logged 3 times All Time" in body
    assert "trending-chart-row__move" not in body


def test_rising_ranks_by_position_across_pages_and_hides_the_edition_counts(row_builder, trending_data):
    body = trending_module.render_trending("rising", 3, None)

    assert current_tab(body) == "Rising"
    assert '<span class="sri__rank">#41</span>' in body
    assert "trending-chart-row" not in body
    assert "7 editions" not in body
    assert "First published in" not in body


@pytest.mark.parametrize(("period", "total_pages"), [("weekly", 3), ("rising", 10), ("now", 10)])
def test_pagination_covers_the_list(row_builder, trending_data, period, total_pages):
    body = trending_module.render_trending(period, 2, None)

    assert f'total-pages="{total_pages}"' in body
    assert 'current-page="2"' in body


def test_a_chart_is_cut_to_the_page(row_builder, trending_data):
    trending_module.render_trending("weekly", 3, None)

    assert len(row_builder) == 5


def test_an_empty_list_says_so(row_builder, trending_data, monkeypatch):
    monkeypatch.setattr(trending_module, "chart_for", lambda period: [])

    assert "Nothing to show here yet." in trending_module.render_trending("daily", 1, None)


def test_reading_states_are_looked_up_once_for_every_row(row_builder, monkeypatch):
    entries = [dict(NOW_ENTRY), dict(NOW_ENTRY, work_id=2)]
    monkeypatch.setattr(trending_module, "cached_get_trending_now", lambda limit, page: entries)
    monkeypatch.setattr(trending_module.Bookshelves, "add_solr_works", lambda books: None)
    calls = []

    def get_states(user, docs):
        calls.append((user, docs))
        return {"key": "state"}

    monkeypatch.setattr(trending_module, "get_reading_states", get_states)

    trending_module.render_trending("now", 1, None)

    assert calls == [(None, [entry["work"] for entry in entries])]
    assert row_builder[0][1]["reading_states"] == {"key": "state"}
    assert [call[1]["seq_index"] for call in row_builder] == [0, 1]


def test_webpy_handler_renders_the_same_body(row_builder, trending_data, webpy_context):
    result = activity_stream().GET("/now")
    # The page's one preview dialog is claimed by whichever render comes first.
    rendered_keys.set(None)

    assert str(result) == trending_module.render_trending("now", 1, None)
    assert context.cssfile == "trending"


def test_webpy_bare_path_redirects_to_rising(webpy_context):
    with pytest.raises(web.HTTPError):
        activity_stream().GET("")

    assert dict(web.ctx.headers)["Location"].endswith("/trending/rising")


def test_webpy_handler_answers_an_unknown_period_with_a_404(webpy_context):
    with pytest.raises(web.HTTPError):
        activity_stream().GET("/sometimes")

    assert web.ctx.status == "404 Not Found"


@pytest.fixture
def client(site_page_app):
    return TestClient(site_page_app(pages), follow_redirects=False)


@pytest.mark.parametrize("period", TRENDING_VIEWS)
def test_each_view_is_served(client, row_builder, trending_data, period):
    response = client.get(f"/trending/{period}")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert f"<title>trending/{period} | Open Library</title>" in response.text
    assert "page-trending" in response.text


def test_bare_path_redirects_to_rising(client):
    response = client.get("/trending")

    assert response.status_code == 303
    assert response.headers["location"] == "/trending/rising"


@pytest.mark.parametrize(("query", "status_code"), [("?page=2", 200), ("?page=abc", 422), ("?page=0", 422)])
def test_page_must_be_a_positive_number(client, row_builder, trending_data, query, status_code):
    assert client.get("/trending/daily" + query).status_code == status_code


def test_unknown_period_is_not_a_page(client):
    assert client.get("/trending/sometimes").status_code == 404


def test_page_reads_nothing_from_webpy(client, row_builder, trending_data, webpy_leftovers):
    response = client.get("/trending/daily")

    assert response.status_code == 200
    assert webpy_leftovers not in response.text
