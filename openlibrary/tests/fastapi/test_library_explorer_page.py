"""`/explore` HTML page on FastAPI.

It renders `library_explorer.html.jinja`. The shell around the page is tested in
`test_site_page.py`; these test the page's own body.
"""

import pytest
from fastapi.testclient import TestClient

from openlibrary.fastapi.library_explorer import pages


@pytest.fixture
def client(site_page_app) -> TestClient:
    return TestClient(site_page_app(pages))


def test_library_explorer_page_renders_the_component(client):
    response = client.get("/explore")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    html = response.text
    assert "<title>Library Explorer | Open Library</title>" in html
    assert '<body class="full-width library-explorer"' in html
    assert html.count("<ol-library-explorer></ol-library-explorer>") == 1
    assert 'src="/static/build/components/production/ol-LibraryExplorer.js"' in html


def test_library_explorer_page_does_not_read_webpy_ctx(client, webpy_leftovers):
    """The page renders without web.py's request state, which a FastAPI request must not touch."""
    response = client.get("/explore")

    assert response.status_code == 200
    assert webpy_leftovers not in response.text
