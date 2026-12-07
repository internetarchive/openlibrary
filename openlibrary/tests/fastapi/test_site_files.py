"""Fixed files served at the site root."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openlibrary.fastapi.site_files import STATIC_DIR, router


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
