"""GET /isbn/... and /ISBN/... on FastAPI."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from openlibrary.fastapi import isbn as fastapi_isbn


@pytest.fixture
def isbn_client(site_page_app, monkeypatch):
    def fake_from_isbn(isbn_or_asin, high_priority=False, allow_import=False):
        return SimpleNamespace(key="/books/OL1M")

    monkeypatch.setattr(fastapi_isbn.Edition, "from_isbn", fake_from_isbn)
    return TestClient(site_page_app(fastapi_isbn.pages))


def test_an_isbn_redirects_to_the_edition(isbn_client):
    response = isbn_client.get("/isbn/9780306406157", follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == "/books/OL1M"


def test_the_json_suffix_is_preserved(isbn_client):
    response = isbn_client.get("/isbn/9780306406157.json", follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == "/books/OL1M.json"


def test_the_uppercase_route_works(isbn_client):
    response = isbn_client.get("/ISBN/9780306406157", follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == "/books/OL1M"


def test_query_params_are_preserved_without_high_priority(isbn_client):
    response = isbn_client.get("/isbn/9780306406157?high_priority=true&v=1", follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == "/books/OL1M?v=1"


def test_the_isbn_is_canonicalized(isbn_client, monkeypatch):
    seen = []

    def fake_from_isbn(isbn_or_asin, high_priority=False, allow_import=False):
        seen.append(isbn_or_asin)
        return SimpleNamespace(key="/books/OL1M")

    monkeypatch.setattr(fastapi_isbn.Edition, "from_isbn", fake_from_isbn)

    isbn_client.get("/isbn/978-0-306-40615-7", follow_redirects=False)

    assert seen == ["9780306406157"]


def test_an_asin_is_not_canonicalized(isbn_client, monkeypatch):
    seen = []

    def fake_from_isbn(isbn_or_asin, high_priority=False, allow_import=False):
        seen.append(isbn_or_asin)
        return SimpleNamespace(key="/books/OL1M")

    monkeypatch.setattr(fastapi_isbn.Edition, "from_isbn", fake_from_isbn)

    isbn_client.get("/isbn/B000FC1PZQ", follow_redirects=False)

    assert seen == ["B000FC1PZQ"]


def test_high_priority_is_passed_through(isbn_client, monkeypatch):
    seen = []

    def fake_from_isbn(isbn_or_asin, high_priority=False, allow_import=False):
        seen.append(high_priority)

    monkeypatch.setattr(fastapi_isbn.Edition, "from_isbn", fake_from_isbn)

    isbn_client.get("/isbn/9780306406157?high_priority=true", follow_redirects=False)

    assert seen == [True]


def test_an_unknown_isbn_is_a_404_page(isbn_client, monkeypatch):
    monkeypatch.setattr(fastapi_isbn.Edition, "from_isbn", lambda **kwargs: None)

    response = isbn_client.get("/isbn/9780306406157")

    assert response.status_code == 404
    assert "404 - Page Not Found" in response.text
    assert "/isbn/9780306406157 does not exist." in response.text


def test_a_lookup_error_keeps_the_webpy_response(isbn_client, monkeypatch):
    def raise_error(**kwargs):
        raise ValueError("boom")

    monkeypatch.setattr(fastapi_isbn.Edition, "from_isbn", raise_error)

    response = isbn_client.get("/isbn/9780306406157")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.text == "ValueError('boom')"
