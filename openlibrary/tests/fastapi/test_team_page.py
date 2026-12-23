"""`/about/team` HTML page on FastAPI.

It renders `about/index.html.jinja`. The shell around the page is tested in
`test_site_page.py`; these test the page's own body.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openlibrary.fastapi.about import pages

if TYPE_CHECKING:
    from fastapi import FastAPI


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI]) -> TestClient:
    return TestClient(site_page_app(pages))


def test_team_page_renders_the_team_filters(client: TestClient):
    response = client.get("/about/team")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    html = response.text
    assert "<title>The Open Library Team | Open Library</title>" in html
    assert '<link href="/static/build/css/page-team.css"' in html
    assert html.count("<h1>The Open Library Team</h1>") == 1
    assert '<div class="teamCards_container"></div>' in html
    # team.js writes the cards, the year choices and the section headings.
    assert '<option value="All" selected>All</option>' in html


def test_team_page_does_not_read_webpy_ctx(client: TestClient, webpy_leftovers: str):
    """The page renders without web.py's request state, which a FastAPI request must not touch."""
    response = client.get("/about/team")

    assert response.status_code == 200
    assert webpy_leftovers not in response.text
