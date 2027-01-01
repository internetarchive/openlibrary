"""/works/OL{work_id}W on FastAPI: the YAML and RDF formats."""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pytest
from fastapi import Response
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


@pytest.fixture
def work_page(site_page_app, monkeypatch):
    page = FakeWork()
    old = FakeWork()
    old["title"] = "Le Travail"
    old["revision"] = 1
    revisions = {(page.key, 1): old}

    class StubSite:
        def get(self, key, revision=None):
            if revision is not None:
                return revisions.get((key, revision))
            return page if key == page.key else None

    monkeypatch.setattr(fastapi_works, "site", SimpleNamespace(get=StubSite))
    client = TestClient(site_page_app(fastapi_works.router), follow_redirects=False)
    return page, client


def test_yaml_serves_the_work(work_page):
    _page, client = work_page

    response = client.get("/works/OL1W.yml")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/x-yaml; charset=utf-8"
    assert "title: The Work" in response.text


def test_yaml_v_serves_that_revision(work_page):
    _page, client = work_page

    response = client.get("/works/OL1W.yml?v=1")

    assert response.status_code == 200
    assert "title: Le Travail" in response.text


def test_yaml_a_non_numeric_v_serves_the_latest_revision(work_page):
    _page, client = work_page

    response = client.get("/works/OL1W.yml?v=abc")

    assert response.status_code == 200
    assert "title: The Work" in response.text


def test_yaml_m_requests_go_to_webpy(work_page, monkeypatch):
    _page, client = work_page
    modes = []

    async def fake_serve_webpy(request):
        modes.append(request.query_params["m"])
        return Response("editor", media_type="text/yaml")

    monkeypatch.setattr(fastapi_works, "serve_webpy", fake_serve_webpy)

    response = client.get("/works/OL1W.yml?m=edit")

    assert response.status_code == 200
    assert response.text == "editor"
    assert modes == ["edit"]


def test_rdf_serves_the_work(work_page):
    _page, client = work_page

    response = client.get("/works/OL1W.rdf")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/rdf+xml")
    assert "frbr:Work" in response.text
    assert "<dcterms:title>The Work</dcterms:title>" in response.text


def test_rdf_m_requests_go_to_webpy(work_page, monkeypatch):
    _page, client = work_page
    modes = []

    async def fake_serve_webpy(request):
        modes.append(request.query_params["m"])
        return Response(status_code=406)

    monkeypatch.setattr(fastapi_works, "serve_webpy", fake_serve_webpy)

    response = client.get("/works/OL1W.rdf?m=history")

    assert response.status_code == 406
    assert modes == ["history"]


def test_rdf_renders_an_empty_date_when_an_edition_has_none(work_page):
    page, client = work_page
    page["editions"] = [{"key": "/books/OL1M", "title": "Edition"}]

    response = client.get("/works/OL1W.rdf")

    assert response.status_code == 200
    assert "<dcterms:date></dcterms:date>" in response.text
    assert "None" not in response.text


def test_the_titled_formats_are_not_served(work_page):
    _page, client = work_page

    for path in ("/works/OL1W/The_Work.yml", "/works/OL1W/The_Work.rdf"):
        assert client.get(path).status_code == 404


def test_a_deleted_work_is_served_as_webpy_did(work_page):
    page, client = work_page
    page.type.key = "/type/delete"
    page["type"] = {"key": "/type/delete"}

    yaml_response = client.get("/works/OL1W.yml")
    assert yaml_response.status_code == 200
    assert "/type/delete" in yaml_response.text
    assert client.get("/works/OL1W.rdf").status_code == 200
