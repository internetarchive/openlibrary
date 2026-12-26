"""/stats/lists and /stats/series: their numbers and the series behind the charts."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from types import SimpleNamespace
from typing import TYPE_CHECKING, ClassVar
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from openlibrary.core.shell.user import ShellUser
from openlibrary.fastapi import list_stats
from openlibrary.fastapi.list_stats import pages

if TYPE_CHECKING:
    from fastapi import FastAPI

TODAY = dt.datetime.now(dt.UTC).date()


def count_docs(days: int, **values) -> list[dict]:
    return [{"_key": (TODAY - dt.timedelta(days=i)).strftime("counts-%Y-%m-%d"), **values} for i in reversed(range(days))]


def list_docs(days: int = 28) -> list[dict]:
    return count_docs(
        days,
        list_activity={"created": 10, "deleted": 1, "added": {"edition": 90, "author": 10}, "removed": {"edition": 5}, "people": 120},
        total_lists=279128,
        list_editors_28d=500,
        list_sizes={"total": 1000, "empty": 100, "one": 550, "to_5": 350, "to_20": 0, "to_100": 0, "over_100": 0, "median": 1},
        most_active_lists=[["/people/alice/lists/OL1L", 12], ["/lists/OL2L", 5], ["/lists/OL9L", 4]],
        series_sizes={"total": 3, "works": 8, "median": 1, "largest": [["/series/OL3L", 8]]},
    )


class FakeSite:
    things: ClassVar = {
        "/people/alice/lists/OL1L": ("Cats <3", "/type/list"),
        "/lists/OL2L": ("Shared", "/type/list"),
        "/lists/OL9L": (None, "/type/delete"),
        "/series/OL3L": ("Dune", "/type/series"),
    }

    def get_many(self, keys):
        return [SimpleNamespace(key=k, name=self.things[k][0], type=SimpleNamespace(key=self.things[k][1])) for k in keys]


def shell_user(is_librarian: bool) -> ShellUser:
    return ShellUser(key="/people/u", displayname="u", created=None, ia_id=None, is_librarian=is_librarian, is_super_librarian=False, open_merges_count=0)


@pytest.fixture
def client_as(site_page_app: Callable[..., FastAPI], monkeypatch: pytest.MonkeyPatch) -> Callable[[ShellUser | None], TestClient]:
    docs = {doc["_key"].removeprefix("counts-"): doc for doc in list_docs()}
    monkeypatch.setattr(list_stats, "_count_docs_by_day", AsyncMock(return_value=docs))
    monkeypatch.setattr(list_stats, "site", SimpleNamespace(get=FakeSite))

    def build(user: ShellUser | None) -> TestClient:
        monkeypatch.setattr("openlibrary.fastapi.shared.site_page.load_shell_user", lambda: user)
        return TestClient(site_page_app(pages), headers={"x-user": "u"} if user else None)

    return build


@pytest.fixture
def client(client_as: Callable[[ShellUser | None], TestClient]) -> TestClient:
    return client_as(None)


@pytest.mark.parametrize("user", [None, shell_user(False)])
def test_only_librarians_see_the_most_active_lists(client_as, user):
    text = client_as(user).get("/stats/lists").text
    assert "alice" not in text
    assert "Cats" not in text
    assert "Most active lists" not in text


def test_librarians_see_lists_and_owners_but_not_deleted_lists(client_as):
    text = client_as(shell_user(True)).get("/stats/lists").text
    assert "Cats &lt;3" in text
    assert 'href="/people/alice/lists/OL1L"' in text
    assert 'href="/people/alice"' in text
    assert "/lists/OL9L" not in text


def test_the_page_renders_when_names_cant_be_read(client_as, monkeypatch: pytest.MonkeyPatch):
    def fail():
        raise RuntimeError

    monkeypatch.setattr(list_stats, "site", SimpleNamespace(get=fail))
    response = client_as(shell_user(True)).get("/stats/lists")
    assert response.status_code == 200
    assert "279,128" in response.text


def test_pages_are_kept_out_of_search_engines(client: TestClient):
    for path in ("/stats/lists", "/stats/series"):
        assert "noindex" in client.get(path).text


def test_list_numbers(client: TestClient):
    text = client.get("/stats/lists").text
    for figure in ("280", "2,800", "140", "500", "90.0%", "55.0%", "279,128"):
        assert figure in text


def test_series_page_shows_dashes_until_counts_exist(client: TestClient):
    response = client.get("/stats/series")
    assert response.status_code == 200
    assert "\u2014" in response.text
    assert 'href="/series/OL3L"' in response.text


def test_a_total_needs_every_day_of_the_window():
    assert list_stats.window_total(list_docs(27), "list", "created", TODAY) is None
    assert list_stats.window_total(list_docs(28), "list", "added", TODAY) == 2800


def test_growth_lines_up_with_the_day_the_lists_were_made():
    docs = {"2026-11-20": {"list_growth": {"created": 10, "two": 3, "five": 1}}}
    series = list_stats.growth_series(docs, ["2026-11-11", "2026-11-12", "2026-11-13"])
    assert series == {"growth_created": [None, 10, None], "growth_two": [None, 3, None], "growth_five": [None, 1, None]}


def test_json_series(fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    docs = {TODAY.isoformat(): list_docs(1)[0]}
    monkeypatch.setattr(list_stats, "_count_docs_by_day", AsyncMock(return_value=docs))
    body = fastapi_client.get("/stats/lists.json", params={"days": 2}).json()
    assert body["series"]["added"] == [None, 100]
    assert body["series"]["people"] == [None, 120]
    assert body["series"]["people_28d"] == [None, 500]
    assert fastapi_client.get("/stats/series.json", params={"days": 2}).json()["series"]["created"] == [None, None]
    assert fastapi_client.get("/stats/lists.json", params={"days": 401}).status_code == 422
