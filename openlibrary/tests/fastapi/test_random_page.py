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
    ("request_lang", "searched_lang"),
    [
        ("fr", "fre"),
        pytest.param("te", None, id="unpopulated language"),
        pytest.param("xx", None, id="unknown language"),
    ],
)
def test_random_redirects_to_an_ebook_in_the_request_language(
    site_page_app: Callable[..., FastAPI], monkeypatch: pytest.MonkeyPatch, request_lang: str, searched_lang: str | None
):
    searches = []

    def ebook_keys(count: int, language: str | None = None):
        searches.append(language)
        return ["/books/OL1M"]

    monkeypatch.setattr(fastapi_home, "get_request_lang", lambda: request_lang)
    monkeypatch.setattr(fastapi_home, "convert_iso_to_marc", {"fr": "fre", "te": "tel"}.get)
    monkeypatch.setattr(fastapi_home, "get_random_borrowable_ebook_keys", ebook_keys)

    response = TestClient(site_page_app(pages), follow_redirects=False).get("/random")

    assert response.status_code == 303
    assert response.headers["location"] == "/books/OL1M"
    assert searches == [searched_lang]
