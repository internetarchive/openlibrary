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


@pytest.mark.parametrize(
    ("preferred_lang", "request_lang", "searched_lang"),
    [
        ("fr", "fr", "fre"),
        pytest.param("la", "en", "lat", id="populated preferred language with untranslated UI"),
        pytest.param("el", "fr", "fre", id="unpopulated preferred language falls back to request language"),
        pytest.param("te", "te", None, id="unpopulated language"),
        pytest.param("xx", "xx", None, id="unknown language"),
    ],
)
def test_random_redirects_to_an_ebook_in_the_request_language(
    site_page_app: Callable[..., FastAPI],
    monkeypatch: pytest.MonkeyPatch,
    preferred_lang: str,
    request_lang: str,
    searched_lang: str | None,
):
    searches = []

    def ebook_keys(count: int, language: str | None = None):
        searches.append(language)
        return ["/books/OL1M"]

    monkeypatch.setattr(fastapi_home, "get_preferred_lang", lambda: preferred_lang)
    monkeypatch.setattr(fastapi_home, "get_request_lang", lambda: request_lang)
    monkeypatch.setattr(fastapi_home, "convert_iso_to_marc", {"en": "eng", "fr": "fre", "la": "lat", "el": "gre", "te": "tel"}.get)
    monkeypatch.setattr(fastapi_home, "get_random_borrowable_ebook_keys", ebook_keys)

    response = TestClient(site_page_app(pages), follow_redirects=False).get("/random")

    assert response.status_code == 303
    assert response.headers["location"] == "/books/OL1M"
    assert searches == [searched_lang]


def test_random_falls_back_to_any_language_when_language_search_is_empty(site_page_app: Callable[..., FastAPI], monkeypatch: pytest.MonkeyPatch):
    searches = []

    def ebook_keys(count: int, language: str | None = None):
        searches.append(language)
        return [] if language is not None else ["/books/OL2M"]

    monkeypatch.setattr(fastapi_home, "get_preferred_lang", lambda: "fr")
    monkeypatch.setattr(fastapi_home, "get_request_lang", lambda: "fr")
    monkeypatch.setattr(fastapi_home, "convert_iso_to_marc", {"fr": "fre"}.get)
    monkeypatch.setattr(fastapi_home, "get_random_borrowable_ebook_keys", ebook_keys)

    response = TestClient(site_page_app(pages), follow_redirects=False).get("/random")

    assert response.status_code == 303
    assert response.headers["location"] == "/books/OL2M"
    assert searches == ["fre", None]


def test_random_returns_404_when_no_ebooks_are_found(site_page_app: Callable[..., FastAPI], monkeypatch: pytest.MonkeyPatch):
    searches = []

    def ebook_keys(count: int, language: str | None = None):
        searches.append(language)
        return []

    monkeypatch.setattr(fastapi_home, "get_preferred_lang", lambda: "fr")
    monkeypatch.setattr(fastapi_home, "get_request_lang", lambda: "fr")
    monkeypatch.setattr(fastapi_home, "convert_iso_to_marc", {"fr": "fre"}.get)
    monkeypatch.setattr(fastapi_home, "get_random_borrowable_ebook_keys", ebook_keys)

    response = TestClient(site_page_app(pages), follow_redirects=False).get("/random")

    assert response.status_code == 404
    assert searches == ["fre", None]
