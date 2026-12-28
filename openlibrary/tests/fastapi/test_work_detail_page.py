"""GET /works/OL{work_id}W.json on FastAPI."""

from __future__ import annotations

import datetime as dt
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from openlibrary.fastapi import works as fastapi_works


class FakeThing(dict):
    def dict(self):
        return dict(self)


def _work(revision: int, title: str) -> FakeThing:
    return FakeThing(key="/works/OL1W", type={"key": "/type/work"}, title=title, revision=revision, last_modified=dt.datetime(2026, 1, 1))


class StubSite:
    versions_queries: list[dict]

    def __init__(self):
        self.versions_queries = []
        self.docs = {
            ("/works/OL1W", None): _work(3, "The Work"),
            ("/works/OL1W", 1): _work(1, "Le Travail"),
            ("/works/OL2W", None): FakeThing(key="/works/OL2W", type={"key": "/type/redirect"}, location="/works/OL1W"),
        }

    def get(self, key, revision=None):
        return self.docs.get((key, revision))

    def _request(self, path, method="GET", data=None):
        assert path == "/versions"
        assert data
        self.versions_queries.append(json.loads(data["query"]))
        return [{"key": "/works/OL1W", "revision": 3, "ip": "10.0.0.1"}]


@pytest.fixture
def work_page(site_page_app, monkeypatch):
    stub = StubSite()
    monkeypatch.setattr(fastapi_works, "site", SimpleNamespace(get=lambda: stub))
    return stub, TestClient(site_page_app(fastapi_works.router))


def test_the_bare_url_serves_the_work_without_redirecting(work_page):
    _stub, client = work_page

    response = client.get("/works/OL1W.json", follow_redirects=False)

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json()["title"] == "The Work"
    assert response.json()["last_modified"] == "2026-01-01T00:00:00"


def test_v_serves_that_revision(work_page):
    _stub, client = work_page

    assert client.get("/works/OL1W.json?v=1").json()["title"] == "Le Travail"


def test_a_merged_work_serves_its_redirect_record(work_page):
    _stub, client = work_page

    response = client.get("/works/OL2W.json")

    assert response.status_code == 200
    assert response.json()["location"] == "/works/OL1W"


def test_an_unknown_work_is_a_404_with_the_key(work_page):
    _stub, client = work_page

    response = client.get("/works/OL9W.json")

    assert response.status_code == 404
    assert response.json() == {"error": "notfound", "key": "/works/OL9W"}


def test_history_lists_versions_without_ips(work_page):
    stub, client = work_page

    response = client.get("/works/OL1W.json?m=history&limit=5&offset=10&_ignored=1")

    assert response.json() == [{"key": "/works/OL1W", "revision": 3}]
    assert stub.versions_queries == [{"key": "/works/OL1W", "sort": "-created", "limit": "5", "offset": "10"}]


def test_other_modes_are_not_served(work_page):
    _stub, client = work_page

    assert client.get("/works/OL1W.json?m=diff").status_code == 404
