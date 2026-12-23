"""Tests for FastAPI's `/query.json`."""

from __future__ import annotations

import json
from collections.abc import Generator
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from infogami.infobase.client import ClientException
from openlibrary.fastapi import query as query_module
from openlibrary.fastapi.query import router

RESULT = '[{"key": "/books/OL1M"}]'


@pytest.fixture
def calls():
    return []


@pytest.fixture
def fake_site(calls):
    def request(sitename, path, method, data):
        calls.append((sitename, path, method, data))
        return RESULT

    return SimpleNamespace(name="/openlibrary", _conn=SimpleNamespace(request=request))


@pytest.fixture
def client(fake_site) -> Generator[TestClient]:
    with patch.object(query_module, "site", SimpleNamespace(get=lambda: fake_site)):
        app = FastAPI()
        app.include_router(router)
        yield TestClient(app)


def test_builds_the_legacy_infobase_query(client: TestClient, calls):
    response = client.get("/query.json", params={"type": "/type/edition", "title": "", "_private": "ignored"})

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.text == RESULT
    assert calls == [("/openlibrary", "/things", "GET", {"query": '{"type": "/type/edition", "title": null}', "details": "true"})]


def test_passes_an_explicit_query_through_unchanged(client: TestClient, calls):
    query = '{"type": "/type/edition", "limit": 5}'

    assert client.get("/query.json", params={"query": query}).status_code == 200
    assert calls[0][3]["query"] == query


def test_valid_jsonp_callback_wraps_the_body(client: TestClient):
    response = client.get("/query.json", params={"callback": "handle"})

    assert response.headers["content-type"] == "application/json"
    assert response.text == f"handle({RESULT});"


def test_invalid_jsonp_callback_is_ignored(client: TestClient):
    response = client.get("/query.json", params={"callback": "not-a-valid-identifier"})

    assert response.text == RESULT


def test_text_true_uses_plain_text(client: TestClient, calls):
    response = client.get("/query.json", params={"type": "/type/edition", "text": "TRUE"})

    assert response.headers["content-type"] == "text/plain"
    assert json.loads(calls[0][3]["query"]) == {"type": "/type/edition", "text": "TRUE"}


def test_head_is_supported(client: TestClient):
    assert client.head("/query.json").status_code == 200


def test_infobase_error_keeps_its_status_and_body(client: TestClient, fake_site):
    def fail(*args, **kwargs):
        raise ClientException("404 Not Found", "missing", '{"error": "notfound"}')

    with patch.object(fake_site._conn, "request", side_effect=fail):
        response = client.get("/query.json")

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/json"
    assert response.text == '{"error": "notfound"}'
