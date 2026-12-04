"""/stats/lists and /stats/series: their numbers, who sees people's names, and the series behind the charts."""

import datetime as dt
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from openlibrary.core.shell.user import ShellUser
from openlibrary.fastapi import list_stats
from openlibrary.fastapi.list_stats import pages

TODAY = dt.date.today()
LIST_ROWS = [
    {"key": "/people/alice/lists/OL1L", "name": "Cats <3", "count": 12, "people": 1, "size": 40},
    {"key": "/lists/OL2L", "name": "Shared", "count": 5, "people": 2, "size": 9},
]


def count_docs(days: int, **values) -> list[dict]:
    return [{"_key": (TODAY - dt.timedelta(days=i)).strftime("counts-%Y-%m-%d"), **values} for i in reversed(range(days))]


def list_docs(days: int = 28) -> list[dict]:
    return count_docs(
        days,
        list_activity={"created": 10, "deleted": 1, "added": {"edition": 90, "author": 10}, "removed": {"edition": 5}},
        list_editors_28d=500,
        new_list_editors_28d=200,
        list_sizes={"total": 1000, "empty": 100, "one": 550, "to_5": 350, "to_20": 0, "to_100": 0, "over_100": 0, "median": 1},
    )


def shell_user(is_librarian: bool) -> ShellUser:
    return ShellUser(key="/people/u", created=None, ia_id=None, is_librarian=is_librarian, is_super_librarian=False, open_merges_count=0)


@pytest.fixture
def client_as(site_page_app, monkeypatch):
    monkeypatch.setattr(list_stats, "get_count_docs", lambda days: list_docs())
    monkeypatch.setattr(list_stats, "get_most_active_lists", AsyncMock(return_value=LIST_ROWS))
    monkeypatch.setattr(list_stats, "get_largest_series", AsyncMock(return_value=[{"key": "/series/OL3L", "name": "Dune", "count": 8}]))

    def build(user: ShellUser | None) -> TestClient:
        monkeypatch.setattr("openlibrary.fastapi.shared.site_page.load_shell_user", lambda: user)
        return TestClient(site_page_app(pages))

    return build


@pytest.mark.parametrize("user", [None, shell_user(False)])
def test_only_librarians_see_whose_list_it_is(client_as, user):
    text = client_as(user).get("/stats/lists").text
    assert "Cats &lt;3" in text
    assert "alice" not in text
    assert 'href="/lists/OL2L"' in text


def test_librarians_see_owners(client_as):
    text = client_as(shell_user(True)).get("/stats/lists").text
    assert 'href="/people/alice/lists/OL1L"' in text
    assert 'href="/people/alice"' in text


def test_series_page_renders(client_as):
    response = client_as(None).get("/stats/series")
    assert response.status_code == 200
    assert 'href="/series/OL3L"' in response.text


def test_list_numbers(client_as):
    text = client_as(None).get("/stats/lists").text
    for figure in ("280", "2,800", "140", "300 returning · 200 first-time", "55.0%", "90.0%"):
        assert figure in text


def test_a_total_needs_every_day_of_the_window():
    assert list_stats.window_total(list_docs(27), "list", "created", TODAY) is None
    assert list_stats.window_total(list_docs(28), "list", "added", TODAY) == 2800


def test_growth_lines_up_with_the_day_the_lists_were_made():
    docs = {"2026-11-20": {"list_growth": {"created": 10, "two": 3, "five": 1}}}
    series = list_stats.growth_series(docs, ["2026-11-11", "2026-11-12", "2026-11-13"])
    assert series == {"growth_created": [None, 10, None], "growth_two": [None, 3, None], "growth_five": [None, 1, None]}


def test_json_series(fastapi_client, monkeypatch):
    docs = {TODAY.isoformat(): list_docs(1)[0]}
    monkeypatch.setattr(list_stats, "_count_docs_by_day", lambda: docs)
    body = fastapi_client.get("/stats/lists.json", params={"days": 2}).json()
    assert body["series"]["added"] == [None, 100]
    assert body["series"]["new_editors_28d"] == [None, 200]
    assert fastapi_client.get("/stats/series.json", params={"days": 2}).json()["series"]["created"] == [None, None]
    assert fastapi_client.get("/stats/lists.json", params={"days": 401}).status_code == 422
