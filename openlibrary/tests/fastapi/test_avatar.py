"""The ``/people/<name>/avatar`` redirect to a member's archive.org picture."""

import pytest
from fastapi.testclient import TestClient

from openlibrary.core.models import User
from openlibrary.fastapi.account import router

AVATARS = {"testuser": "https://archive.org/services/img/@testuser-archive"}


@pytest.fixture
def client(site_page_app, monkeypatch) -> TestClient:
    monkeypatch.setattr(User, "get_avatar_url", AVATARS.get)
    return TestClient(site_page_app(router), follow_redirects=False)


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_avatar_redirects_to_the_archive_org_picture(client, method):
    response = client.request(method, "/people/testuser/avatar")
    assert response.status_code == 303
    assert response.headers["location"] == AVATARS["testuser"]


def test_avatar_of_an_unknown_member_is_not_found(client):
    assert client.get("/people/nobody/avatar").status_code == 404


@pytest.mark.usefixtures("webpy_leftovers")
def test_concurrent_requests_each_get_their_own_avatar(site_page_app, fetch_concurrently, monkeypatch):
    """Each member's avatar redirects to their own picture: never another request's, or web.py's leftovers."""
    monkeypatch.setattr(User, "get_avatar_url", lambda username: f"https://archive.org/services/img/@{username}-archive")
    names = [f"member-{i:02d}" for i in range(12)]

    responses = fetch_concurrently(site_page_app(router), [(f"/people/{name}/avatar", {}) for name in names])

    for name, response in zip(names, responses, strict=True):
        assert response.status_code == 303
        assert response.headers["location"] == f"https://archive.org/services/img/@{name}-archive"
