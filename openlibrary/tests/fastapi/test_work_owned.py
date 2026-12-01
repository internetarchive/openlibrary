"""Tests for the FastAPI "Books I Own" endpoints (#7293)."""

from unittest.mock import AsyncMock, patch

import pytest


@pytest.fixture
def mock_owned_model():
    with (
        patch("openlibrary.core.models.Bookshelves.is_owned", new_callable=AsyncMock) as is_owned_mock,
        patch("openlibrary.core.models.Bookshelves.add_owned", new_callable=AsyncMock) as add_owned_mock,
        patch("openlibrary.core.models.Bookshelves.remove_owned", new_callable=AsyncMock) as remove_owned_mock,
    ):
        is_owned_mock.return_value = False
        add_owned_mock.return_value = 1
        remove_owned_mock.return_value = 1
        yield is_owned_mock, add_owned_mock, remove_owned_mock


class TestWorkOwnedGet:
    def test_get_returns_owned_true(self, fastapi_client, mock_authenticated_user, mock_owned_model):
        is_owned_mock, _, _ = mock_owned_model
        is_owned_mock.return_value = True

        response = fastapi_client.get("/works/OL123W/owned.json")

        assert response.status_code == 200
        assert response.json() == {"owned": True, "rows_affected": 0}
        is_owned_mock.assert_awaited_once_with("testuser", 123)

    def test_get_requires_authentication(self, fastapi_client):
        response = fastapi_client.get("/works/OL123W/owned.json")
        assert response.status_code == 401


class TestWorkOwnedPost:
    def test_post_marks_owned_with_edition(self, fastapi_client, mock_authenticated_user, mock_owned_model):
        _, add_owned_mock, remove_owned_mock = mock_owned_model

        response = fastapi_client.post(
            "/works/OL123W/owned.json",
            data={"owned": "true", "edition_id": "/books/OL42M"},
        )

        assert response.status_code == 200
        assert response.json() == {"owned": True, "rows_affected": 1}
        add_owned_mock.assert_awaited_once_with("testuser", 123, 42)
        remove_owned_mock.assert_not_called()

    def test_post_accepts_edition_olid_without_path_prefix(self, fastapi_client, mock_authenticated_user, mock_owned_model):
        _, add_owned_mock, _ = mock_owned_model

        response = fastapi_client.post("/works/OL123W/owned.json", data={"edition_id": "OL42M"})

        assert response.status_code == 200
        assert response.json() == {"owned": True, "rows_affected": 1}
        add_owned_mock.assert_awaited_once_with("testuser", 123, 42)

    def test_post_without_edition_is_rejected(self, fastapi_client, mock_authenticated_user, mock_owned_model):
        _, add_owned_mock, _ = mock_owned_model

        response = fastapi_client.post("/works/OL123W/owned.json", data={"owned": "true"})

        assert response.status_code == 422
        add_owned_mock.assert_not_called()

    def test_post_owned_false_removes(self, fastapi_client, mock_authenticated_user, mock_owned_model):
        _, add_owned_mock, remove_owned_mock = mock_owned_model

        response = fastapi_client.post("/works/OL123W/owned.json", data={"owned": "false"})

        assert response.status_code == 200
        assert response.json() == {"owned": False, "rows_affected": 1}
        remove_owned_mock.assert_awaited_once_with("testuser", 123)
        add_owned_mock.assert_not_called()

    def test_post_requires_authentication(self, fastapi_client):
        response = fastapi_client.post("/works/OL123W/owned.json", data={"edition_id": "OL42M"})
        assert response.status_code == 401

    @pytest.mark.parametrize("path", ["/works/OLnot-a-numberW/owned.json", "/works/OL0W/owned.json"])
    def test_post_rejects_invalid_work_id(self, fastapi_client, mock_authenticated_user, path):
        response = fastapi_client.post(path, data={"edition_id": "OL42M"})
        assert response.status_code == 422

    @pytest.mark.parametrize("edition_id", ["bad", "/works/OL42W", "/books/not-a-number"])
    def test_post_rejects_malformed_edition_id(self, fastapi_client, mock_authenticated_user, edition_id):
        response = fastapi_client.post("/works/OL123W/owned.json", data={"owned": "true", "edition_id": edition_id})
        assert response.status_code == 422
