"""`/trending/{period}`: the page body, and the web.py handler that renders it."""

import datetime as dt
from unittest.mock import MagicMock

import pytest
import web
from fastapi.testclient import TestClient

from openlibrary.fastapi import trending as trending_module
from openlibrary.fastapi.trending import pages
from openlibrary.utils.request_context import RequestContextVars, req_context
from openlibrary.views.loanstats import SINCE_DAYS, TRENDING_NOW_LIMIT, activity_stream

NOW_ENTRY = {
    "work_id": 1,
    "bookshelf_id": 1,
    "created": dt.datetime(2026, 12, 1, 12),
    "work": {"key": "/works/OL1W", "title": "Logged Now", "availability": {"status": "open"}},
}
RANKED_ENTRY = {
    "work_id": 2,
    "cnt": 3,
    "work": {"key": "/works/OL2W", "title": "Logged Ranked", "availability": {"status": "borrowable"}},
}


@pytest.fixture
def row_macro(monkeypatch):
    """Record the row macro's calls and render a stand-in row."""
    calls = []

    def fake(name, args, **kwargs):
        calls.append((name, args, kwargs))
        return {"__body__": f"<li>{args[0]['title']}</li>"}

    monkeypatch.setattr(trending_module, "render_macro", fake)
    return calls


@pytest.fixture
def trending_data(monkeypatch):
    now = [dict(NOW_ENTRY)]
    ranked = [dict(RANKED_ENTRY)]
    monkeypatch.setattr(trending_module, "cached_get_trending_now", lambda limit, page: now)
    monkeypatch.setattr(trending_module, "cached_get_most_logged_books", lambda **kwargs: ranked)
    monkeypatch.setattr(trending_module.Bookshelves, "add_solr_works", lambda books: None)
    monkeypatch.setattr(trending_module, "get_reading_states", lambda user, docs: {})
    monkeypatch.setattr(trending_module, "datestr", lambda when: "3 days ago")
    return now, ranked


@pytest.fixture(autouse=True)
def request_context():
    # Every render reads the request's language; these tests call the renderer directly.
    req_context.set(RequestContextVars(None, "test", "en", True, False))


@pytest.fixture
def webpy_context(monkeypatch):
    web.ctx.path = "/trending/now"
    web.ctx.env = web.ctx.environ = web.storage(REQUEST_METHOD="GET", QUERY_STRING="")
    web.ctx.headers = []
    web.ctx.home = web.ctx.realhome = "http://localhost"
    monkeypatch.setattr("openlibrary.accounts.get_current_user", lambda: None)


def test_now_renders_the_page(row_macro, trending_data):
    body = trending_module.render_trending("now", 1, None)

    assert "<h1>Trending Books: Now</h1>" in body
    assert "See what readers from the community are adding to their bookshelves" in body
    assert '<li class="selected">' in body
    assert "Earliest trending data is from October 2017" not in body
    assert "<li>Logged Now</li>" in body

    name, args, kwargs = row_macro[0]
    assert name == "SearchResultsWork"
    assert args == (trending_data[0][0]["work"],)
    assert kwargs == {
        "extra": "Someone marked as Want to Read 3 days ago",
        "availability": {"status": "open"},
        "seq_index": 0,
        "include_dropper": True,
        "reading_states": {},
        "debug": False,
    }


def test_ranked_period_logs_the_count(row_macro, trending_data):
    body = trending_module.render_trending("weekly", 1, None)

    assert "<h1>Trending Books: This Week</h1>" in body
    assert "<li>Logged Ranked</li>" in body
    assert row_macro[0][2]["extra"] == "Logged 3 times This Week"


def test_forever_notes_when_the_data_starts(row_macro, trending_data):
    body = trending_module.render_trending("forever", 1, None)

    assert "Earliest trending data is from October 2017" in body


def test_pagination_shows_the_requested_page(row_macro, trending_data):
    body = trending_module.render_trending("daily", 2, None)

    assert 'total-pages="10"' in body
    assert 'current-page="2"' in body


def test_reading_states_are_looked_up_once_for_every_row(row_macro, monkeypatch):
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
    assert row_macro[0][2]["reading_states"] == {"key": "state"}
    assert [call[2]["seq_index"] for call in row_macro] == [0, 1]


def test_webpy_handler_renders_the_same_body(row_macro, trending_data, webpy_context):
    result = activity_stream().GET("/now")

    assert str(result) == trending_module.render_trending("now", 1, None)


@pytest.mark.parametrize(("query", "page"), [("", 1), ("page=3", 3)])
def test_webpy_handler_asks_for_the_requested_page(trending_data, webpy_context, monkeypatch, query, page):
    web.ctx.env = web.ctx.environ = web.storage(REQUEST_METHOD="GET", QUERY_STRING=query)
    mock_cached = MagicMock(return_value=[])
    monkeypatch.setattr(trending_module, "cached_get_trending_now", mock_cached)

    activity_stream().GET("/now")

    mock_cached.assert_called_once_with(limit=TRENDING_NOW_LIMIT, page=page)


def test_webpy_handler_redirects_a_bare_path(webpy_context):
    with pytest.raises(web.HTTPError):
        activity_stream().GET("")

    assert web.ctx.status == "303 See Other"
    assert ("Location", "http://localhost/trending/now") in web.ctx.headers


def test_webpy_handler_answers_an_unknown_period_with_a_404(webpy_context):
    with pytest.raises(web.HTTPError):
        activity_stream().GET("/sometimes")

    assert web.ctx.status == "404 Not Found"


@pytest.fixture
def client(site_page_app):
    return TestClient(site_page_app(pages), follow_redirects=False)


@pytest.mark.parametrize(
    ("period", "label"),
    [("now", "Now"), ("daily", "Today"), ("weekly", "This Week"), ("monthly", "This Month"), ("yearly", "This Year"), ("forever", "All Time")],
)
def test_each_period_is_served(client, row_macro, trending_data, period, label):
    response = client.get(f"/trending/{period}")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert f"<title>trending/{period} | Open Library</title>" in response.text
    assert f"<h1>Trending Books: {label}</h1>" in response.text
    assert f'<a href="/trending/{period}">{label}</a>' in response.text


def test_bare_path_redirects_to_now(client):
    for path in ("/trending", "/trending/"):
        response = client.get(path)

        assert response.status_code == 303
        assert response.headers["location"] == "/trending/now"


@pytest.mark.parametrize(("query", "expected"), [("?page=2", 2), ("?page=abc", 1), ("?page=0", 1)])
def test_unusable_page_numbers_fall_back_to_the_first(client, row_macro, trending_data, monkeypatch, query, expected):
    requested = []
    monkeypatch.setattr(trending_module, "cached_get_most_logged_books", lambda **kwargs: requested.append(kwargs["page"]) or [])

    response = client.get("/trending/daily" + query)

    assert response.status_code == 200
    assert requested == [expected]


def test_unknown_period_is_not_a_page(client):
    assert client.get("/trending/sometimes").status_code == 404


def test_page_reads_nothing_from_webpy(client, row_macro, trending_data, webpy_leftovers):
    response = client.get("/trending/daily")

    assert response.status_code == 200
    assert webpy_leftovers not in response.text


def test_period_labels_stay_in_sync_with_the_periods():
    assert trending_module.period_labels().keys() == SINCE_DAYS.keys()
