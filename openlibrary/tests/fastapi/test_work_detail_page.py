"""/works/OL{work_id}W on FastAPI: the JSON/YAML and RDF formats."""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from openlibrary.fastapi import works as fastapi_works


class FakeWork(dict):
    def __init__(self):
        super().__init__(
            key="/works/OL1W",
            title="The Work",
            subjects=["Fiction"],
            authors=[],
            editions=[],
            links=[],
        )
        self.key = "/works/OL1W"
        self.last_modified = dt.datetime(2026, 1, 1)
        self.created = dt.datetime(2025, 1, 1)
        self.revision = 3
        self.type = SimpleNamespace(key="/type/work")

    def dict(self):
        return dict(self)

    def url(self):
        return "/works/OL1W/The_Work"

    def get_authors(self):
        return []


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


def test_yaml_returns_the_work(work_page):
    _page, client = work_page

    response = client.get("/works/OL1W/The_Work.yml")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/yaml")
    assert "title: The Work" in response.text


def test_the_rdf_format_returns_rdf(work_page):
    _page, client = work_page

    response = client.get("/works/OL1W/The_Work.rdf")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/rdf+xml")
    assert "frbr:Work" in response.text
    assert "<dcterms:title>The Work</dcterms:title>" in response.text


def test_the_widget_renders(work_page, monkeypatch):
    _page, client = work_page
    monkeypatch.setattr(
        fastapi_works,
        "get_availability",
        lambda kind, olids: {"OL1W": {"status": "open", "openlibrary_edition": "OL1M"}},
    )

    response = client.get("/works/OL1W/widget")

    assert response.status_code == 200
    assert "<title>The Work</title>" in response.text
    assert ">Read</a>" in response.text
    assert 'href="//testserver/works/OL1W"' in response.text


def test_adding_a_cover_saves_it(work_page, monkeypatch):
    _page, client = work_page
    saved = []
    kind = SimpleNamespace(
        category="b",
        images=lambda page: [],
        save=lambda page, ids, **kwargs: saved.append((ids, kwargs)),
    )
    monkeypatch.setattr(fastapi_works, "IMAGE_KINDS", {"/type/work": kind})
    monkeypatch.setattr(fastapi_works, "upload_to_coverstore", lambda *a, **kw: {"id": 123})

    response = client.post("/works/OL1W/add-cover", data={"url": "https://example.com/cover.jpg"})

    assert response.status_code == 200
    assert "Saved!" in response.text
    assert 'data-image-id="123"' in response.text
    assert saved == [([123], {"new_id": 123, "url": "https://example.com/cover.jpg"})]


@pytest.mark.parametrize("suffix", ["", ".json"])
def test_observations_require_a_login(work_page, suffix):
    _page, client = work_page

    response = client.get(f"/works/OL1W/observations{suffix}", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/account/login"


@pytest.mark.parametrize("suffix", ["", ".json"])
def test_observations_return_the_patrons_records(work_page, monkeypatch, suffix):
    _page, client = work_page
    monkeypatch.setattr(fastapi_works.accounts, "get_current_user", lambda: SimpleNamespace(key="/people/alice"))
    monkeypatch.setattr(
        fastapi_works,
        "Observations",
        SimpleNamespace(
            get_patron_observations=lambda username, work_id: [{"type": "star", "value": 5}],
            get_key_value_pair=lambda kind, value: SimpleNamespace(key=kind, value=value),
        ),
    )

    response = client.get(f"/works/OL1W/observations{suffix}")

    assert response.status_code == 200
    assert response.json() == {"star": [5]}


@pytest.mark.parametrize("suffix", ["", ".json"])
def test_adding_and_removing_observations(work_page, monkeypatch, suffix):
    _page, client = work_page
    monkeypatch.setattr(fastapi_works.accounts, "get_current_user", lambda: SimpleNamespace(key="/people/alice"))
    persisted = []
    removed = []
    monkeypatch.setattr(
        fastapi_works,
        "Observations",
        SimpleNamespace(
            persist_observation=lambda username, work_id, observation, action: persisted.append((username, work_id, observation, action)),
            remove_observations=lambda username, work_id: removed.append((username, work_id)),
        ),
    )

    response = client.post(f"/works/OL1W/observations{suffix}", json={"observation": "star", "action": "add"})
    assert response.status_code == 200
    assert response.json() == {"success": "Observations added"}
    assert persisted == [("alice", "1", "star", "add")]

    response = client.delete(f"/works/OL1W/observations{suffix}")
    assert response.status_code == 200
    assert response.json() == {"success": "Observations removed"}
    assert removed == [("alice", "1")]


@pytest.mark.parametrize("method", ["get", "post", "delete"])
@pytest.mark.parametrize("suffix", ["", ".json"])
def test_non_numeric_work_id_returns_404_for_observations(work_page, monkeypatch, method, suffix):
    _page, client = work_page
    monkeypatch.setattr(fastapi_works.accounts, "get_current_user", lambda: SimpleNamespace(key="/people/alice"))
    monkeypatch.setattr(fastapi_works, "Observations", SimpleNamespace())

    response = getattr(client, method)(f"/works/OLabcW/observations{suffix}")

    assert response.status_code == 404
