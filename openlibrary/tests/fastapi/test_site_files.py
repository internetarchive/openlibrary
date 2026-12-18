"""Fixed files served at the site root."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openlibrary.fastapi.site_files import STATIC_ROOT, router


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_opensearch_xml_serves_the_static_file_as_plain_text(client):
    response = client.get("/opensearch.xml?q=ignored")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/plain"
    assert response.content == (STATIC_ROOT / "opensearch.xml").read_bytes()
    assert b"<OpenSearchDescription" in response.content


def test_opensearch_xml_answers_head(client):
    response = client.head("/opensearch.xml")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/plain"
    assert response.headers["content-length"] == str(len((STATIC_ROOT / "opensearch.xml").read_bytes()))


def test_opensearch_xml_redirects_the_trailing_slash(client):
    response = client.get("/opensearch.xml/", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "http://testserver/opensearch.xml"


@pytest.mark.parametrize("suffix", [".json", ".yml", ".rdf"])
def test_opensearch_xml_does_not_serve_format_suffixes(client, suffix):
    assert client.get(f"/opensearch.xml{suffix}").status_code == 404
