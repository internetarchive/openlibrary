"""List export pages: `/…/lists|series/OL…L/{title}/export` on FastAPI."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from openlibrary.fastapi import lists as fastapi_lists


class FakeDoc:
    def __init__(self, key: str, **data):
        self.key = key
        self.data = data

    def get(self, key, default=None):
        return self.data.get(key, default)

    def url(self) -> str:
        return self.key

    def get_authors(self) -> list:
        return self.data.get("authors", [])


class FakeBook(FakeDoc):
    def __init__(self, key: str, first_publish_year=None, **data):
        super().__init__(key, **data)
        # Like a real Work: a property backed by Solr, not a key of the document.
        self.first_publish_year = first_publish_year

    def get_publish_year(self):
        return self.data.get("publish_year")


class FakeList:
    name = "My List"


BOOK = FakeBook(
    "/books/OL1M",
    title="A & B",
    publishers=["Publisher"],
    publish_date="2001",
    publish_places=["Place"],
    publish_year=2001,
    authors=[FakeDoc("/authors/OL1A", name="Alice")],
)
WORK = FakeBook("/works/OL1W", title="A Work", first_publish_year=1999, authors=[FakeDoc("/authors/OL2A", name="Bob")])
AUTHOR = FakeDoc("/authors/OL3A", name="Carol", birth_date="1900", death_date="1980")


class FakeSite:
    def __init__(self, lst):
        self.lst = lst
        self.keys = []

    def get(self, key):
        self.keys.append(key)
        return self.lst


@pytest.fixture
def client(site_page_app):
    return TestClient(site_page_app(fastapi_lists.exports))


@pytest.fixture
def export(monkeypatch):
    """A list with one edition, one work and one author, and no infobase."""
    exported = {"editions": [BOOK], "works": [WORK], "authors": [AUTHOR]}
    raw_data = {"editions": [{"title": "A & B"}], "works": [], "authors": []}

    def fake(lst, raw=False):
        return raw_data if raw else exported

    mock = MagicMock(side_effect=fake)
    monkeypatch.setattr(fastapi_lists, "get_list_exports", mock)
    monkeypatch.setattr(fastapi_lists, "site", MagicMock(get=lambda: FakeSite(FakeList())))
    return mock


def test_a_missing_list_is_404(client, monkeypatch):
    monkeypatch.setattr(fastapi_lists, "site", MagicMock(get=lambda: FakeSite(None)))

    response = client.get("/people/alice/lists/OL1L/My_List/export")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert "404 - Page Not Found" in response.text


def test_the_bare_url_redirects_to_the_readable_url(client, export):
    response = client.get("/people/alice/lists/OL1L/export?format=json", follow_redirects=False)

    assert response.status_code == 301
    assert response.headers["Location"] == "/people/alice/lists/OL1L/My_List/export?format=json"


def test_a_wrong_title_redirects_to_the_readable_url(client, export):
    response = client.get("/people/alice/lists/OL1L/Wrong/export", follow_redirects=False)

    assert response.status_code == 301
    assert response.headers["Location"] == "/people/alice/lists/OL1L/My_List/export"


@pytest.mark.parametrize("prefix", ["lists", "series"])
def test_a_public_export_redirects_without_a_username(client, export, prefix):
    response = client.get(f"/{prefix}/OL1L/export", follow_redirects=False)

    assert response.status_code == 301
    assert response.headers["Location"] == f"/{prefix}/OL1L/My_List/export"


@pytest.mark.parametrize("prefix", ["lists", "series"])
def test_a_public_export_uses_the_matching_key(client, export, monkeypatch, prefix):
    fake_site = FakeSite(FakeList())
    monkeypatch.setattr(fastapi_lists, "site", MagicMock(get=lambda: fake_site))

    response = client.get(f"/{prefix}/OL1L/My_List/export?format=json")

    assert response.status_code == 200
    assert fake_site.keys == [f"/{prefix}/OL1L"]


def test_json_is_the_raw_export_data(client, export):
    response = client.get("/people/alice/lists/OL1L/My_List/export?format=json")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"editions": [{"title": "A & B"}], "works": [], "authors": []}
    assert export.call_args.kwargs == {"raw": True}


def test_yaml_is_the_raw_export_data(client, export):
    response = client.get("/people/alice/lists/OL1L/My_List/export?format=yaml")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/yaml")
    assert "title: A & B" in response.text


def test_html_links_the_records_at_the_site_root(client, export):
    response = client.get("/people/alice/lists/OL1L/My_List/export?format=html")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "<title>My List - Editions</title>" in response.text
    assert 'href="http://testserver/books/OL1M"' in response.text
    assert 'href="http://testserver/authors/OL1A"' in response.text
    assert "1999" in response.text


def test_html_escapes_a_record_title(client, export):
    response = client.get("/people/alice/lists/OL1L/My_List/export?format=html")

    assert "A &amp; B" in response.text
    assert "A & B" not in response.text


def test_an_unknown_format_is_404(client, export):
    response = client.get("/people/alice/lists/OL1L/My_List/export?format=csv")

    assert response.status_code == 404


def test_bibtex_has_its_content_type_and_escaped_fields(client, export):
    response = client.get("/people/alice/lists/OL1L/My_List/export?format=bibtex")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert "@Book{OL1M," in response.text
    assert "title: {A \\& B}," in response.text
    assert "author: {Alice}," in response.text
    assert "first_publish_year: {1999}" in response.text
    assert "@Author{OL3A," in response.text


def test_series_exports_use_the_series_key(client, export, monkeypatch):
    fake_site = FakeSite(FakeList())
    monkeypatch.setattr(fastapi_lists, "site", MagicMock(get=lambda: fake_site))

    response = client.get("/people/alice/series/OL1L/My_List/export?format=json")

    assert response.status_code == 200
    assert export.call_args.args[0] is fake_site.lst


def test_head_is_answered_like_get(client, export):
    response = client.head("/people/alice/lists/OL1L/My_List/export")

    assert response.status_code == 200
    assert response.text == ""


@pytest.mark.parametrize("export_format", ["html", "bibtex"])
def test_a_flagged_request_is_challenged_for_the_formats_people_read(client, export, export_format):
    response = client.get(f"/people/alice/lists/OL1L/My_List/export?format={export_format}", headers={"x-ol-verify-human": "1"}, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/verify_human?next=")


@pytest.mark.parametrize("export_format", ["json", "yaml"])
def test_a_flagged_request_is_not_challenged_for_json_and_yaml(client, export, export_format):
    response = client.get(f"/people/alice/lists/OL1L/My_List/export?format={export_format}", headers={"x-ol-verify-human": "1"}, follow_redirects=False)

    assert response.status_code == 200
