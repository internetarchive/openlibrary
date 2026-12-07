"""The ``/people/<name>/avatar`` redirect to a member's archive.org picture."""

import pytest
import web
from fastapi.testclient import TestClient

from openlibrary.core.models import User
from openlibrary.fastapi.account import pages
from openlibrary.plugins.upstream import mybooks

AVATARS = {"testuser": "https://archive.org/services/img/@testuser-archive"}


@pytest.fixture
def client(site_page_app, monkeypatch) -> TestClient:
    monkeypatch.setattr(User, "get_avatar_url", AVATARS.get)
    return TestClient(site_page_app(pages), follow_redirects=False)


def test_avatar_redirects_to_the_archive_org_picture(client):
    response = client.get("/people/testuser/avatar")
    assert response.status_code == 303
    assert response.headers["location"] == AVATARS["testuser"]


def test_avatar_answers_head(client):
    response = client.head("/people/testuser/avatar")
    assert response.status_code == 303
    assert response.headers["location"] == AVATARS["testuser"]


def test_avatar_of_an_unknown_member_is_not_found(client):
    assert client.get("/people/nobody/avatar").status_code == 404


@pytest.mark.parametrize("username", ["testuser", "nobody"])
def test_webpy_handler_answers_the_same(client, monkeypatch, username):
    """Until web.py's handler is retired, both servers answer a member's avatar the same way."""
    monkeypatch.setattr(web.ctx, "home", "", raising=False)
    monkeypatch.setattr(web.ctx, "path", f"/people/{username}/avatar", raising=False)
    monkeypatch.setattr(web.ctx, "headers", [], raising=False)
    monkeypatch.setattr(web.ctx, "status", "200 OK", raising=False)
    response = client.get(f"/people/{username}/avatar")
    with pytest.raises(web.HTTPError):
        mybooks.avatar().GET(username)
    assert int(web.ctx.status.split()[0]) == response.status_code
    assert dict(web.ctx.headers).get("Location") == response.headers.get("location")
