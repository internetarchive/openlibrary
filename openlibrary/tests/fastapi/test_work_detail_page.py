"""/works/OL{work_id}W on FastAPI: the JSON/YAML and RDF formats."""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from openlibrary.fastapi import works as fastapi_works


class FakeWork(dict):
    def __init__(self):
        self.key = "/works/OL1W"
        self.last_modified = dt.datetime(2026, 1, 1)
        self.created = dt.datetime(2025, 1, 1)
        self.revision = 3
        self.type = SimpleNamespace(key="/type/work")
        super().__init__(
            key=self.key,
            title="The Work",
            subjects=["Fiction"],
            authors=[],
            editions=[],
            links=[],
            type={"key": self.type.key},
            last_modified=self.last_modified,
            created=self.created,
            revision=self.revision,
        )

    def dict(self):
        return dict(self)

    def url(self):
        return "/works/OL1W/The_Work"


@pytest.fixture
def work_page(site_page_app, monkeypatch):
    page = FakeWork()

    class StubSite:
        def get(self, key):
            return page if key == page.key else None

    monkeypatch.setattr(fastapi_works, "site", SimpleNamespace(get=StubSite))
    client = TestClient(site_page_app(fastapi_works.router))
    return page, client


def test_the_bare_json_url_redirects_to_the_title(work_page):
    _page, client = work_page

    response = client.get("/works/OL1W.json", follow_redirects=False)

    assert response.status_code == 301
    assert response.headers["location"] == "/works/OL1W/The_Work.json"


def test_json_returns_the_work(work_page):
    _page, client = work_page

    response = client.get("/works/OL1W/The_Work.json")

    assert response.status_code == 200
    assert response.json()["title"] == "The Work"


def test_json_encodes_non_json_safe_values(work_page):
    _page, client = work_page

    response = client.get("/works/OL1W/The_Work.json")

    assert response.status_code == 200
    data = response.json()
    assert data["last_modified"] == "2026-01-01T00:00:00"
    assert data["created"] == "2025-01-01T00:00:00"
    assert data["revision"] == 3


def test_a_deleted_work_returns_404(work_page):
    page, client = work_page
    page.type = SimpleNamespace(key="/type/delete")

    for path in ("/works/OL1W/The_Work.json", "/works/OL1W/The_Work.yml", "/works/OL1W/The_Work.rdf"):
        assert client.get(path).status_code == 404


def test_yaml_returns_the_work(work_page):
    _page, client = work_page

    response = client.get("/works/OL1W/The_Work.yml")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/yaml")
    assert "title: The Work" in response.text


def test_the_bare_rdf_url_redirects_to_the_title(work_page):
    _page, client = work_page

    response = client.get("/works/OL1W.rdf", follow_redirects=False)

    assert response.status_code == 301
    assert response.headers["location"] == "/works/OL1W/The_Work.rdf"


def test_the_rdf_format_returns_rdf(work_page):
    _page, client = work_page

    response = client.get("/works/OL1W/The_Work.rdf")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/rdf+xml")
    assert "frbr:Work" in response.text
    assert "<dcterms:title>The Work</dcterms:title>" in response.text
