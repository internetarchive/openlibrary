"""GET .json of a work, an edition, an author and a person on FastAPI."""

from __future__ import annotations

import datetime as dt

import pytest
from fastapi.testclient import TestClient

from openlibrary.core import infobase_async
from openlibrary.fastapi import documents

WORK = {"key": "/works/OL1W", "type": {"key": "/type/work"}, "title": "The Work", "revision": 3}
OLD_WORK = {**WORK, "title": "Le Travail", "revision": 1}
EDITION = {"key": "/books/OL1M", "type": {"key": "/type/edition"}, "title": "The Edition", "revision": 2}
AUTHOR = {"key": "/authors/OL1A", "type": {"key": "/type/author"}, "name": "An Author", "revision": 4}
PERSON = {"key": "/people/ann", "type": {"key": "/type/user"}, "displayname": "Ann", "revision": 5}
REDIRECT = {"key": "/works/OL2W", "type": {"key": "/type/redirect"}, "location": "/works/OL1W"}


@pytest.fixture
def work_client(site_page_app, monkeypatch):
    calls = []

    async def get(key):
        return {"/works/OL1W": WORK, "/works/OL2W": REDIRECT, "/books/OL1M": EDITION, "/authors/OL1A": AUTHOR, "/people/ann": PERSON}.get(key)

    async def get_revisions(pairs):
        return {("/works/OL1W", 1): OLD_WORK} if list(pairs) == [("/works/OL1W", 1)] else {}

    async def get_versions(key, author=None, offset=0, limit=20):
        calls.append((key, author, offset, limit))
        return [{"key": key, "revision": 3, "created": dt.datetime(2026, 1, 1, 12, 0, 0, 5)}]

    monkeypatch.setattr(infobase_async, "get", get)
    monkeypatch.setattr(infobase_async, "get_revisions", get_revisions)
    monkeypatch.setattr(infobase_async, "get_versions", get_versions)
    return calls, TestClient(site_page_app(documents.router))


def test_the_bare_url_serves_the_work_without_redirecting(work_client):
    _calls, client = work_client

    response = client.get("/works/OL1W.json", follow_redirects=False)

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == WORK


def test_v_serves_that_revision(work_client):
    _calls, client = work_client

    assert client.get("/works/OL1W.json?v=1").json()["title"] == "Le Travail"
    assert client.get("/works/OL1W.json?v=9").status_code == 404
    assert client.get("/works/OL1W.json?v=abc").json() == WORK


def test_a_merged_work_serves_its_redirect_record(work_client):
    _calls, client = work_client

    response = client.get("/works/OL2W.json")

    assert response.status_code == 200
    assert response.json()["location"] == "/works/OL1W"


def test_an_unknown_work_is_a_404_with_the_key(work_client):
    _calls, client = work_client

    response = client.get("/works/OL9W.json")

    assert response.status_code == 404
    assert response.json() == {"error": "notfound", "key": "/works/OL9W"}


@pytest.mark.parametrize("work_id", ["abc", "1x2", "١٢"])
def test_a_work_id_that_is_not_a_number_is_a_404_without_a_lookup(work_client, work_id):
    calls, client = work_client

    for query in ("", "?v=1", "?m=history"):
        assert client.get(f"/works/OL{work_id}W.json{query}").status_code == 404
    assert calls == []


def test_history_lists_the_versions(work_client):
    calls, client = work_client

    response = client.get("/works/OL1W.json?m=history&limit=5&offset=10&author=/people/x&_ignored=1")

    assert response.json() == [{"key": "/works/OL1W", "revision": 3, "created": "2026-01-01 12:00:00.000005"}]
    assert calls == [("/works/OL1W", "/people/x", 10, 5)]
    client.get("/works/OL1W.json?m=history&limit=abc")
    assert calls[-1] == ("/works/OL1W", None, 0, 20)


@pytest.mark.parametrize("mode", ["diff", "edit", "permission", "backlinks", "revert"])
def test_a_mode_with_no_json_is_a_406(work_client, mode):
    _calls, client = work_client

    assert client.get(f"/works/OL1W.json?m={mode}").status_code == 406


def test_an_unknown_mode_redirects_without_it(work_client):
    _calls, client = work_client

    response = client.get("/works/OL1W.json?v=1&m=nonsense&x=2", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/works/OL1W.json?v=1&x=2"
    assert client.get("/works/OL1W.json?m=nonsense", follow_redirects=False).headers["location"] == "/works/OL1W.json"


@pytest.mark.parametrize(
    ("kind", "doc"),
    [("books/OL1M", EDITION), ("authors/OL1A", AUTHOR)],
)
def test_editions_and_authors_are_served_the_same_way(work_client, kind, doc):
    calls, client = work_client
    other = kind.replace("1", "9")
    junk = kind.replace("1", "x")

    assert client.get(f"/{kind}.json", follow_redirects=False).json() == doc
    assert client.get(f"/{other}.json").json() == {"error": "notfound", "key": f"/{other}"}
    assert client.get(f"/{junk}.json").status_code == 404
    client.get(f"/{kind}.json?m=history")
    assert calls == [(f"/{kind}", None, 0, 20)]


def test_a_person_is_served_by_username(work_client):
    calls, client = work_client

    assert client.get("/people/ann.json", follow_redirects=False).json() == PERSON
    assert client.get("/people/bob.json").json() == {"error": "notfound", "key": "/people/bob"}
    client.get("/people/ann.json?m=history")
    assert calls == [("/people/ann", None, 0, 20)]


def test_a_callback_wraps_the_document_and_the_history(work_client):
    _calls, client = work_client

    response = client.get("/works/OL1W.json?callback=handle.it")

    assert response.headers["content-type"] == "application/json"
    assert response.text.startswith('handle.it({"key": "/works/OL1W"')
    assert response.text.endswith("});")
    assert client.get("/works/OL1W.json?m=history&callback=cb").text.startswith('cb([{"key": "/works/OL1W"')


def test_a_callback_that_is_not_a_name_is_ignored(work_client):
    _calls, client = work_client

    for callback in ("1bad(", "a-b", "cb%0A"):
        assert client.get("/works/OL1W.json", params={"callback": callback}).json() == WORK
    assert client.get("/works/OL9W.json?callback=cb").json() == {"error": "notfound", "key": "/works/OL9W"}


def test_people_keys_with_control_characters_are_not_looked_up(work_client):
    calls, client = work_client

    assert client.get("/people/a%00b.json").status_code == 404
    assert client.get("/people/a%0Ab.json?m=history").status_code == 404
    assert calls == []
