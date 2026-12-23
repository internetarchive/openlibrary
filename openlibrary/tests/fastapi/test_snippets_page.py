"""`/snippets` HTML page on FastAPI.

It renders `snippets.html.jinja`. The shell around the page is tested in
`test_site_page.py`; these test the page's own body.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from openlibrary.core.shell.user import ShellUser
from openlibrary.fastapi.snippets import pages

if TYPE_CHECKING:
    from fastapi import FastAPI

COVERS = "https://covers.example"


@pytest.fixture(autouse=True)
def covers_host(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("openlibrary.fastapi.snippets.get_coverstore_public_url", lambda: COVERS)


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI]) -> TestClient:
    return TestClient(site_page_app(pages))


@pytest.fixture
def super_librarian(monkeypatch: pytest.MonkeyPatch):
    user = ShellUser(key="/people/admin", displayname="admin", created=None, ia_id=None, is_librarian=True, is_super_librarian=True, open_merges_count=0)
    monkeypatch.setattr("openlibrary.fastapi.shared.site_page.load_shell_user", lambda: user)


def test_snippets_page_renders_the_empty_grid(client: TestClient):
    response = client.get("/snippets")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    html = response.text
    assert "<title>Snippets | Open Library</title>" in html
    assert '<link href="/static/build/css/page-snippets.css"' in html
    assert html.count("<h1>Snippets</h1>") == 1
    assert f'data-covers-host="{COVERS}"' in html
    # snippets.js replaces the loading line with the cards.
    assert '<li class="snippets-grid__status">Loading snippets…</li>' in html


@pytest.mark.parametrize("user", [None, "reader"])
def test_only_super_librarians_get_the_delete_control(client: TestClient, user: str | None):
    headers = {"x-user": user} if user else {}
    assert 'data-can-delete="false"' in client.get("/snippets", headers=headers).text


def test_super_librarians_get_the_delete_control(client: TestClient, super_librarian):
    assert 'data-can-delete="true"' in client.get("/snippets", headers={"x-user": "admin"}).text


def test_snippets_page_does_not_read_webpy_ctx(client: TestClient, webpy_leftovers: str):
    """The page renders without web.py's request state, which a FastAPI request must not touch."""
    response = client.get("/snippets", headers={"x-user": "reader"})

    assert response.status_code == 200
    assert webpy_leftovers not in response.text
