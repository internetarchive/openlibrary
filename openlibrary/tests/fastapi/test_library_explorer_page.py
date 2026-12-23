"""`/explore` HTML page on FastAPI.

It renders `library_explorer.html.jinja`. The shell around the page is tested in
`test_site_page.py`; these test the page's own body.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openlibrary.fastapi import library_explorer
from openlibrary.fastapi.library_explorer import pages

if TYPE_CHECKING:
    from fastapi import FastAPI


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI]) -> TestClient:
    return TestClient(site_page_app(pages))


def test_library_explorer_page_renders_the_component(client: TestClient):
    response = client.get("/explore")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    html = response.text
    assert "<title>Library Explorer | Open Library</title>" in html
    assert '<body class="full-width library-explorer"' in html
    assert html.count("<ol-library-explorer></ol-library-explorer>") == 1
    assert 'src="/static/build/components/production/ol-LibraryExplorer.js"' in html


def test_library_explorer_page_loads_its_translations_before_the_component(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(library_explorer, "get_request_lang", lambda: "es")

    html = client.get("/explore").text

    catalog = '<script src="/static/build/i18n/es.explore.js"></script>'
    assert html.index(catalog) < html.index("ol-LibraryExplorer.js")


def test_library_explorer_page_in_english_loads_no_translations(client: TestClient):
    assert ".explore.js" not in client.get("/explore").text


def test_library_explorer_page_does_not_read_webpy_ctx(client: TestClient, webpy_leftovers: str):
    """The page renders without web.py's request state, which a FastAPI request must not touch."""
    response = client.get("/explore")

    assert response.status_code == 200
    assert webpy_leftovers not in response.text
