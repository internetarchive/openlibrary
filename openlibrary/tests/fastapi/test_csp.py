"""The report-only Content-Security-Policy on pages FastAPI serves itself."""

import pytest
from fastapi.responses import HTMLResponse
from fastapi.routing import APIRoute

from openlibrary.utils import csp


@pytest.fixture
def html_route(fastapi_client):
    """A FastAPI HTML page, ahead of the catch-all proxy to web.py."""
    route = APIRoute("/__csp_test", lambda: HTMLResponse("<p>page</p>"))
    fastapi_client.app.router.routes.insert(0, route)
    yield "/__csp_test"
    fastapi_client.app.router.routes.remove(route)


def test_html_pages_get_the_policy(fastapi_client, html_route):
    assert fastapi_client.get(html_route).headers[csp.HEADER] == csp.POLICY


def test_json_does_not_get_the_policy(fastapi_client):
    assert csp.HEADER not in fastapi_client.get("/health").headers
