"""`/trending/{period}`: the page body, and the web.py handler that renders it."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import pytest
import web
from fastapi.testclient import TestClient

from openlibrary.fastapi import trending as trending_module
from openlibrary.fastapi.trending import pages
from openlibrary.utils.request_context import RequestContextVars, rendered_keys, req_context
from openlibrary.views.loanstats import activity_stream

if TYPE_CHECKING:
    from fastapi import FastAPI

NOW_ENTRY = {
    "work_id": 1,
    "bookshelf_id": 1,
    "created": dt.datetime(2026, 12, 1, 12),
    "work": web.storage(key="/works/OL1W", title="Logged Now", availability={"status": "open"}),
}
RANKED_ENTRY = {
    "work_id": 2,
    "cnt": 3,
    "work": web.storage(key="/works/OL2W", title="Logged Ranked", availability={"status": "borrowable"}),
}


@pytest.fixture
def row_builder(monkeypatch: pytest.MonkeyPatch):
    """Record each row's build call, and build the real row without the lending lookups."""
    calls = []
    real = trending_module.build_search_result_row

    def build(work: Any, **kwargs: Any):
        calls.append((work, kwargs))
        merged: dict[str, Any] = {**kwargs, "cta": False}
        return real(work, **merged)

    monkeypatch.setattr(trending_module, "build_search_result_row", build)
    return calls


def fresh(entry: dict[str, Any]) -> dict[str, Any]:
    """The row builder writes onto its work, so every fetch gets its own copy."""
    return dict(entry, work=web.storage(entry["work"]))


@pytest.fixture
def trending_data(monkeypatch: pytest.MonkeyPatch):
    now, ranked = fresh(NOW_ENTRY), fresh(RANKED_ENTRY)
    monkeypatch.setattr(trending_module, "cached_get_trending_now", lambda limit, page: [fresh(now)])
    monkeypatch.setattr(trending_module, "cached_get_most_logged_books", lambda **kwargs: [fresh(ranked)])
    monkeypatch.setattr(trending_module.Bookshelves, "add_solr_works", lambda books: None)
    monkeypatch.setattr(trending_module, "get_reading_states", lambda user, docs: {})
    monkeypatch.setattr(trending_module, "datestr", lambda when: "3 days ago")
    return now, ranked


@pytest.fixture(autouse=True)
def request_context():
    # Every render reads the request's language; these tests call the renderer directly.
    req_context.set(RequestContextVars(None, "test", "en", True, False))


@pytest.fixture
def webpy_context(monkeypatch: pytest.MonkeyPatch):
    web.ctx.path = "/trending/now"
    web.ctx.env = web.ctx.environ = web.storage(REQUEST_METHOD="GET", QUERY_STRING="")
    web.ctx.headers = []
    web.ctx.home = web.ctx.realhome = "http://localhost"
    monkeypatch.setattr("openlibrary.accounts.get_current_user", lambda: None)


def test_now_renders_the_page(row_builder, trending_data):
    body = trending_module.render_trending("now", 1, None)

    assert "<h1>Trending Books: Now</h1>" in body
    assert "See what readers from the community are adding to their bookshelves" in body
    assert '<li class="selected">' in body
    assert "Earliest trending data is from October 2017" not in body
    assert "Logged Now" in body
    assert "Someone marked as Want to Read 3 days ago" in body


def test_ranked_period_logs_the_count(row_builder, trending_data):
    body = trending_module.render_trending("weekly", 1, None)

    assert "<h1>Trending Books: This Week</h1>" in body
    assert "Logged Ranked" in body
    assert "Logged 3 times This Week" in body


def test_forever_notes_when_the_data_starts(row_builder, trending_data):
    body = trending_module.render_trending("forever", 1, None)

    assert "Earliest trending data is from October 2017" in body


def test_pagination_shows_the_requested_page(row_builder, trending_data):
    body = trending_module.render_trending("daily", 2, None)

    assert 'total-pages="10"' in body
    assert 'current-page="2"' in body


def test_reading_states_are_looked_up_once_for_every_row(row_builder, monkeypatch: pytest.MonkeyPatch):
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


def test_webpy_handler_answers_an_unknown_period_with_a_404(webpy_context):
    with pytest.raises(web.HTTPError):
        activity_stream().GET("/sometimes")

    assert web.ctx.status == "404 Not Found"


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI]) -> TestClient:
    return TestClient(site_page_app(pages), follow_redirects=False)


@pytest.mark.parametrize(
    ("period", "label"),
    [("now", "Now"), ("daily", "Today"), ("weekly", "This Week"), ("monthly", "This Month"), ("yearly", "This Year"), ("forever", "All Time")],
)
def test_each_period_is_served(client: TestClient, row_builder, trending_data, period: str, label: str):
    response = client.get(f"/trending/{period}")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert f"<title>trending/{period} | Open Library</title>" in response.text
    assert f"<h1>Trending Books: {label}</h1>" in response.text
    assert f'<a href="/trending/{period}">{label}</a>' in response.text


def test_bare_path_redirects_to_now(client: TestClient):
    response = client.get("/trending")

    assert response.status_code == 303
    assert response.headers["location"] == "/trending/now"


@pytest.mark.parametrize(("query", "status_code"), [("?page=2", 200), ("?page=abc", 422), ("?page=0", 422)])
def test_page_must_be_a_positive_number(client: TestClient, row_builder, trending_data, query: str, status_code: int):
    assert client.get("/trending/daily" + query).status_code == status_code


def test_unknown_period_is_not_a_page(client: TestClient):
    assert client.get("/trending/sometimes").status_code == 404


def test_page_reads_nothing_from_webpy(client: TestClient, row_builder, trending_data, webpy_leftovers: str):
    response = client.get("/trending/daily")

    assert response.status_code == 200
    assert webpy_leftovers not in response.text


def test_availability_comes_from_solr_without_asking_archive_org(row_builder, monkeypatch: pytest.MonkeyPatch):
    def archive_org(*args: Any, **kwargs: Any):
        raise AssertionError("the page asked archive.org for availability")

    monkeypatch.setattr("openlibrary.core.lending.get_availability", archive_org)
    monkeypatch.setattr("openlibrary.core.lending.get_availability_async", archive_org)
    edition: dict[str, Any] = {"key": "/books/OL1M", "ia": ["borrowme"], "ebook_access": "borrowable"}
    entry = dict(NOW_ENTRY, work=web.storage(key="/works/OL1W", title="Logged Now", ebook_access="borrowable", editions={"docs": [edition]}))
    monkeypatch.setattr(trending_module, "cached_get_trending_now", lambda limit, page: [entry])
    monkeypatch.setattr(trending_module.Bookshelves, "add_solr_works", lambda books: None)
    monkeypatch.setattr(trending_module, "get_reading_states", lambda user, docs: {})
    monkeypatch.setattr(trending_module, "datestr", lambda when: "3 days ago")

    trending_module.render_trending("now", 1, None)

    assert edition["availability"]["identifier"] == "borrowme"
    assert edition["availability"]["from_ebook_access"]
