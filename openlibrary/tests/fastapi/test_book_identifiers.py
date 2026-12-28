"""`/oclc/{key}` and `/ia/{key}` on FastAPI: redirect identifiers to their book pages."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from openlibrary import accounts
from openlibrary.fastapi import book_identifiers
from openlibrary.fastapi.book_identifiers import pages
from openlibrary.plugins.importapi import code as importapi_code

if TYPE_CHECKING:
    from fastapi import FastAPI


class FakeSite:
    def __init__(self):
        self.queries: list[dict] = []
        self.results: list[tuple[dict, list[str]]] = []

    def things(self, query: dict) -> list[str]:
        self.queries.append(query)
        for expected, result in self.results:
            if all(query.get(key) == value for key, value in expected.items()):
                return result
        return []


class FixedSite:
    def __init__(self, current_site: FakeSite):
        self._site = current_site

    def get(self) -> FakeSite:
        return self._site


@pytest.fixture
def fake_site() -> FakeSite:
    return FakeSite()


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI], fake_site: FakeSite, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(book_identifiers, "site", FixedSite(fake_site))
    return TestClient(site_page_app(pages), follow_redirects=False)


def test_oclc_redirects_to_the_matching_edition(client: TestClient, fake_site: FakeSite):
    fake_site.results = [({"type": "/type/edition", "oclc_numbers": "123 456"}, ["/books/OL1M"])]

    response = client.get("/oclc/123_456")

    assert response.status_code == 302
    assert response.headers["location"] == "/books/OL1M"
    assert fake_site.queries == [{"type": "/type/edition", "oclc_numbers": "123 456"}]


def test_oclc_keeps_the_extension_and_query_string(client: TestClient, fake_site: FakeSite):
    fake_site.results = [({"type": "/type/edition", "oclc_numbers": "123 456"}, ["/books/OL1M"])]

    response = client.get("/oclc/123_456.json?foo=bar")

    assert response.status_code == 302
    assert response.headers["location"] == "/books/OL1M.json?foo=bar"


def test_ia_redirects_to_the_edition_with_that_ocaid(client: TestClient, fake_site: FakeSite):
    fake_site.results = [({"type": "/type/edition", "ocaid": "abc_123"}, ["/books/OL1M"])]

    response = client.get("/ia/abc_123")

    assert response.status_code == 302
    assert response.headers["location"] == "/books/OL1M"
    assert fake_site.queries == [{"type": "/type/edition", "ocaid": "abc_123"}]


def test_ia_tries_source_records_and_volumes_before_importing(client: TestClient, fake_site: FakeSite):
    fake_site.results = [
        ({"type": "/type/edition", "source_records": "ia:abc123"}, ["/books/OL2M"]),
        ({"type": "/type/volume", "ia_id": "abc123"}, ["/books/OL3M"]),
    ]

    response = client.get("/ia/abc123")

    assert response.status_code == 302
    assert response.headers["location"] == "/books/OL2M"
    assert fake_site.queries[:2] == [
        {"type": "/type/edition", "ocaid": "abc123"},
        {"type": "/type/edition", "source_records": "ia:abc123"},
    ]


def test_ia_imports_a_missing_record_and_redirects_to_its_wrapper(client: TestClient, fake_site: FakeSite, monkeypatch: pytest.MonkeyPatch):
    imported = []
    monkeypatch.setattr(accounts, "RunAs", lambda username: nullcontext())
    monkeypatch.setattr(importapi_code.ia_importapi, "ia_import", lambda value, require_marc=False: imported.append((value, require_marc)))

    response = client.get("/ia/abc123")

    assert response.status_code == 302
    assert response.headers["location"] == "/books/ia:abc123"
    assert imported == [("abc123", True)]
    assert len(fake_site.queries) == 3


def test_unknown_oclc_shows_the_not_found_page(client: TestClient):
    response = client.get("/oclc/999")

    assert response.status_code == 404
    html = response.text
    assert "<title>/oclc/999 is not found | Open Library</title>" in html
    assert "404 - Page Not Found" in html
    assert "/oclc/999 does not exist." in html
