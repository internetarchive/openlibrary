"""The report-only Content-Security-Policy on pages FastAPI serves itself."""

import pytest
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.routing import APIRoute

from openlibrary.utils import csp


@pytest.fixture
def add_route(fastapi_client):
    """Adds FastAPI routes ahead of the catch-all proxy to web.py, for one test."""
    added = []

    def add(path, endpoint):
        route = APIRoute(path, endpoint)
        fastapi_client.app.router.routes.insert(0, route)
        added.append(route)
        return path

    yield add
    for route in added:
        fastapi_client.app.router.routes.remove(route)


def test_html_pages_get_the_policy(fastapi_client, add_route):
    path = add_route("/__csp_test", lambda: HTMLResponse("<p>page</p>"))

    assert fastapi_client.get(path).headers[csp.HEADER] == csp.POLICY


def test_a_response_with_no_content_type_gets_the_policy(fastapi_client, add_route):
    # As on web.py, which often sets none for a page.
    path = add_route("/__csp_test", lambda: RedirectResponse("/", status_code=303))

    response = fastapi_client.get(path, follow_redirects=False)

    assert "content-type" not in response.headers
    assert response.headers[csp.HEADER] == csp.POLICY


def test_json_does_not_get_the_policy(fastapi_client):
    assert csp.HEADER not in fastapi_client.get("/health").headers
