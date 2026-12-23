"""/stats/readinglog: its numbers and the series behind the charts."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from types import SimpleNamespace
from typing import TYPE_CHECKING, ClassVar
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openlibrary.fastapi import list_stats, readinglog_stats
from openlibrary.fastapi.readinglog_stats import pages

if TYPE_CHECKING:
    from fastapi import FastAPI

TODAY = dt.date.today()
SHELVED = {"want_to_read": 60, "currently_reading": 10, "already_read": 25, "stopped_reading": 5}
TOTALS = {
    "shelves": {"want_to_read": 3000, "currently_reading": 400, "already_read": 1500, "stopped_reading": 100},
    "stars": {"1": 10, "2": 10, "3": 20, "4": 60, "5": 100},
    "readers": 812345,
    "raters": 4321,
}


def readinglog_docs(days: int = 28) -> list[dict]:
    return [
        {
            "_key": (TODAY - dt.timedelta(days=i)).strftime("counts-%Y-%m-%d"),
            "readinglog_activity": {"shelved": SHELVED, "rated": {"1": 1, "2": 0, "3": 1, "4": 3, "5": 5}, "people": 40},
            "readinglog_people_28d": 900,
            "readinglog_totals": TOTALS,
            "readinglog_top": {"want_to_read": [["/works/OL1W", 7], ["/works/OL2W", 3]], "already_read": [], "rated": [["/works/OL1W", 4]]},
        }
        for i in reversed(range(days))
    ]


class FakeSite:
    things: ClassVar = {"/works/OL1W": ("Dune <1965>", "/type/work"), "/works/OL2W": (None, "/type/redirect")}

    def get_many(self, keys):
        return [SimpleNamespace(key=k, title=self.things[k][0], name=None, type=SimpleNamespace(key=self.things[k][1])) for k in keys]


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI], monkeypatch: pytest.MonkeyPatch) -> TestClient:
    docs = {doc["_key"].removeprefix("counts-"): doc for doc in readinglog_docs()}
    monkeypatch.setattr(list_stats, "_count_docs_by_day", AsyncMock(return_value=docs))
    monkeypatch.setattr(list_stats, "site", SimpleNamespace(get=FakeSite))
    monkeypatch.setattr("openlibrary.fastapi.shared.site_page.load_shell_user", lambda: None)
    return TestClient(site_page_app(pages))


def test_readinglog_numbers(client: TestClient):
    text = client.get("/stats/readinglog").text
    # 100 a day shelved and 10 rated over 28 days; people over the last 28 days; all-time totals.
    for figure in ("2,800", "280", "900", "812,345", "4,321", "3,000", "60.0%", "4.15"):
        assert figure in text
    assert "noindex" in text


def test_cards_carry_their_stacked_parts(client: TestClient):
    text = client.get("/stats/readinglog").text
    assert 'data-key="shelved_want_to_read"' in text
    assert 'data-color="var(--color-stats-shelf-want-to-read)"' in text
    assert 'data-key="rated_5"' in text


def test_most_shelved_books_show_titles_and_skip_redirects(client: TestClient):
    text = client.get("/stats/readinglog").text
    assert "Dune &lt;1965&gt;" in text
    assert 'href="/works/OL1W"' in text
    assert "/works/OL2W" not in text
    assert "Most read" not in text


def test_the_page_shows_dashes_until_counts_exist(site_page_app: Callable[..., FastAPI], monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(list_stats, "_count_docs_by_day", AsyncMock(return_value={}))
    monkeypatch.setattr("openlibrary.fastapi.shared.site_page.load_shell_user", lambda: None)
    response = TestClient(site_page_app(pages)).get("/stats/readinglog")
    assert response.status_code == 200
    assert "—" in response.text


def test_net_change_is_the_next_days_totals_less_the_days_own():
    def totals(want: int) -> dict:
        return {"readinglog_totals": {"shelves": dict.fromkeys(SHELVED, 0) | {"want_to_read": want}}}

    docs = {"2026-11-10": totals(100), "2026-11-11": totals(130), "2026-11-12": totals(120)}
    series = readinglog_stats.readinglog_series(docs, ["2026-11-09", "2026-11-10", "2026-11-11", "2026-11-12"])
    assert series["net_want_to_read"] == [None, 30, -10, None]
    assert series["net_already_read"] == [None, 0, 0, None]


def test_json_series(fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    docs = {TODAY.isoformat(): readinglog_docs(1)[0]}
    monkeypatch.setattr(readinglog_stats, "_count_docs_by_day", AsyncMock(return_value=docs))
    series = fastapi_client.get("/stats/readinglog.json", params={"days": 2}).json()["series"]
    assert series["shelved"] == [None, 100]
    assert series["shelved_want_to_read"] == [None, 60]
    assert series["rated"] == [None, 10]
    assert series["rated_5"] == [None, 5]
    assert series["people"] == [None, 40]
    assert series["people_28d"] == [None, 900]
