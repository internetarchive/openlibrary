from unittest.mock import patch
from urllib.parse import quote

import pytest

from openlibrary.accounts.model import generate_hash
from openlibrary.config import LOGIN_COOKIE_NAME

COUNT = {"likes": 3, "dislikes": 1}


@pytest.mark.parametrize("url", ["/api/likes", "/api/likes?key="])
def test_missing_key(fastapi_client, url):
    response = fastapi_client.get(url)
    assert response.status_code == 400
    assert response.json() == {"detail": "key is required"}


@pytest.mark.parametrize("url", ["/api/likes", "/api/likes.json"])
def test_anonymous(fastapi_client, url):
    with patch("openlibrary.core.likes.Likes.get_count", return_value=COUNT), patch("openlibrary.core.likes.Likes.patron_liked") as patron_liked:
        response = fastapi_client.get(url, params={"key": "/works/OL1W"})
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {**COUNT, "patron_liked": False}
    patron_liked.assert_not_called()


@pytest.mark.parametrize("url", ["/api/likes", "/api/likes.json"])
def test_head(fastapi_client, url):
    with patch("openlibrary.core.likes.Likes.get_count", return_value=COUNT):
        response = fastapi_client.head(url, params={"key": "/works/OL1W"})
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.content == b""


@pytest.mark.parametrize("liked", [True, False])
def test_logged_in(fastapi_client, mock_optional_authenticated_user, liked):
    with (
        patch("openlibrary.core.likes.Likes.get_count", return_value=COUNT),
        patch("openlibrary.core.likes.Likes.patron_liked", return_value=liked) as patron_liked,
    ):
        response = fastapi_client.get("/api/likes", params={"key": "/works/OL1W"})
    assert response.json() == {**COUNT, "patron_liked": liked}
    patron_liked.assert_called_once_with(mock_optional_authenticated_user.username, "/works/OL1W")


def test_signed_session_cookie(fastapi_client):
    session = "/people/reader,2026-01-01T00:00:00"
    signature = generate_hash("test-secret", session)
    cookie = quote(f"{session},{signature}")
    with (
        patch("openlibrary.fastapi.auth.get_secret_key", return_value="test-secret"),
        patch("openlibrary.core.likes.Likes.get_count", return_value=COUNT),
        patch("openlibrary.core.likes.Likes.patron_liked", return_value=True) as patron_liked,
    ):
        response = fastapi_client.get("/api/likes.json", params={"key": "/works/OL1W"}, headers={"Cookie": f"{LOGIN_COOKIE_NAME}={cookie}"})
    assert response.json() == {**COUNT, "patron_liked": True}
    patron_liked.assert_called_once_with("reader", "/works/OL1W")
