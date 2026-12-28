"""`/random` on FastAPI: redirect to a random borrowable ebook."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from openlibrary.fastapi import home as fastapi_home
from openlibrary.fastapi.home import pages

if TYPE_CHECKING:
    from fastapi import FastAPI


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI]) -> TestClient:
    return TestClient(site_page_app(pages), follow_redirects=False)


def _random_sources(monkeypatch: pytest.MonkeyPatch, *, marc_lang: str | None, populated: set[str]):
    calls = []
    monkeypatch.setattr(fastapi_home, "convert_iso_to_marc", lambda lang: marc_lang)
    monkeypatch.setattr(fastapi_home, "get_populated_languages", lambda: populated)

    def keys(count: int, language: str | None = None):
        calls.append((count, language))
        return ["/books/OL1M"]

    monkeypatch.setattr(fastapi_home, "get_random_borrowable_ebook_keys", keys)
    return calls


def test_random_redirects_to_a_borrowable_ebook_in_a_populated_language(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    calls = _random_sources(monkeypatch, marc_lang="eng", populated={"eng"})

    response = client.get("/random")

    assert response.status_code == 303
    assert response.headers["location"] == "/books/OL1M"
    assert calls == [(1000, "eng")]


def test_random_does_not_filter_by_an_unpopulated_language(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    calls = _random_sources(monkeypatch, marc_lang="xyz", populated={"eng"})

    response = client.get("/random")

    assert response.status_code == 303
    assert calls == [(1000, None)]


def test_random_uses_the_request_language(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    calls = _random_sources(monkeypatch, marc_lang="fre", populated={"fre"})
    monkeypatch.setattr(fastapi_home, "get_request_lang", lambda: "fr")

    response = client.get("/random")

    assert response.status_code == 303
    assert calls == [(1000, "fre")]
