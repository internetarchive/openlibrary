"""Fixed files at the site root on FastAPI, and their web.py handlers while those still exist."""

import pytest
import web
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openlibrary.fastapi.site_files import STATIC_DIR, router
from openlibrary.plugins.openlibrary import code as openlibrary_code


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_opensearch_xml_serves_the_static_file_as_plain_text(client):
    response = client.get("/opensearch.xml?q=ignored")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/plain"
    assert response.content == (STATIC_DIR / "opensearch.xml").read_bytes()
    assert b"<OpenSearchDescription" in response.content


def test_opensearch_xml_answers_head(client):
    response = client.head("/opensearch.xml")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/plain"
    assert response.headers["content-length"] == str(len((STATIC_DIR / "opensearch.xml").read_bytes()))


def test_webpy_handler_serves_the_same_opensearch_xml(client, monkeypatch):
    """Until web.py's handler is retired, both servers send the same body and Content-Type."""
    monkeypatch.setattr(web.ctx, "headers", [], raising=False)
    monkeypatch.setattr(web.ctx, "status", "200 OK", raising=False)
    result = openlibrary_code.opensearchxml().GET()
    assert dict(web.ctx.headers)["Content-Type"] == client.get("/opensearch.xml").headers["content-type"]
    assert result.data.encode() == client.get("/opensearch.xml").content
