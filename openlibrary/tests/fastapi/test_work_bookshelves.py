"""Tests for the FastAPI work bookshelves endpoints."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from openlibrary.fastapi.auth import AuthenticatedUser

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

    from openlibrary.fastapi.auth import AuthenticatedUser


@pytest.fixture
def mock_bookshelves_model():
    with (
        patch("openlibrary.core.models.Bookshelves.get_users_read_status_of_work", new_callable=AsyncMock) as read_status_mock,
        patch("openlibrary.core.models.Bookshelves.add", new_callable=AsyncMock) as add_mock,
        patch("openlibrary.core.models.Bookshelves.remove", new_callable=AsyncMock) as remove_mock,
    ):
        read_status_mock.return_value = None
        yield read_status_mock, add_mock, remove_mock


class TestWorkBookshelvesGet:
    def test_get_work_bookshelves_returns_summary(self, fastapi_client: TestClient):
        counts = {
            "want_to_read": 2,
            "currently_reading": 3,
            "already_read": 5,
            "stopped_reading": 1,
        }

        with patch("openlibrary.core.models.Bookshelves.get_work_summary", new_callable=AsyncMock, return_value=counts) as summary_mock:
            response = fastapi_client.get("/works/OL123W/bookshelves.json")

        assert response.status_code == 200
        assert response.json() == {"counts": counts}
        summary_mock.assert_awaited_once_with("123")


class TestWorkBookshelvesPost:
    def test_post_adds_work_to_bookshelf(self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, mock_bookshelves_model):
        read_status_mock, add_mock, remove_mock = mock_bookshelves_model
        add_mock.return_value = 1

        response = fastapi_client.post(
            "/works/OL123W/bookshelves.json",
            data={"bookshelf_id": "1", "edition_id": "/books/OL42M"},
        )

        assert response.status_code == 200
        assert response.json() == {"bookshelves_affected": 1}
        read_status_mock.assert_called_once_with("testuser", "123")
        add_mock.assert_awaited_once_with(username="testuser", bookshelf_id="1", work_id="123", edition_id=42)
        remove_mock.assert_not_called()

    def test_post_accepts_edition_olid_without_path_prefix(self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, mock_bookshelves_model):
        _, add_mock, _ = mock_bookshelves_model
        add_mock.return_value = 1

        response = fastapi_client.post(
            "/works/OL123W/bookshelves.json",
            data={"bookshelf_id": "2", "edition_id": "OL42M"},
        )

        assert response.status_code == 200
        assert response.json() == {"bookshelves_affected": 1}
        add_mock.assert_awaited_once_with(username="testuser", bookshelf_id="2", work_id="123", edition_id=42)

    def test_post_removes_work_from_bookshelf(self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, mock_bookshelves_model):
        read_status_mock, add_mock, remove_mock = mock_bookshelves_model
        read_status_mock.return_value = 2
        remove_mock.return_value = 1

        response = fastapi_client.post("/works/OL123W/bookshelves.json", data={"bookshelf_id": "-1"})

        assert response.status_code == 200
        assert response.json() == {"bookshelves_affected": 1}
        remove_mock.assert_awaited_once_with(username="testuser", work_id="123", bookshelf_id="2")
        add_mock.assert_not_called()

    def test_post_toggles_current_bookshelf_off(self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, mock_bookshelves_model):
        read_status_mock, add_mock, remove_mock = mock_bookshelves_model
        read_status_mock.return_value = 2
        remove_mock.return_value = 1

        response = fastapi_client.post("/works/OL123W/bookshelves.json", data={"bookshelf_id": "2"})

        assert response.status_code == 200
        assert response.json() == {"bookshelves_affected": 1}
        remove_mock.assert_awaited_once_with(username="testuser", work_id="123", bookshelf_id="2")
        add_mock.assert_not_called()

    def test_dont_remove_prevents_toggle_removal(self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, mock_bookshelves_model):
        read_status_mock, add_mock, remove_mock = mock_bookshelves_model
        read_status_mock.return_value = 2
        add_mock.return_value = 1

        response = fastapi_client.post("/works/OL123W/bookshelves.json", data={"bookshelf_id": "2", "dont_remove": "true"})

        assert response.status_code == 200
        assert response.json() == {"bookshelves_affected": 1}
        add_mock.assert_awaited_once_with(username="testuser", bookshelf_id="2", work_id="123", edition_id=None)
        remove_mock.assert_not_called()

    @pytest.mark.parametrize("data", [{"bookshelf_id": "5"}, {}])
    def test_invalid_or_missing_bookshelf_returns_error(
        self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, mock_bookshelves_model, data: dict[str, Any]
    ):
        _, add_mock, remove_mock = mock_bookshelves_model

        response = fastapi_client.post("/works/OL123W/bookshelves.json", data=data)

        assert response.status_code == 200
        assert response.json() == {"error": "Invalid bookshelf"}
        add_mock.assert_not_called()
        remove_mock.assert_not_called()

    def test_post_requires_authentication(self, fastapi_client: TestClient):
        response = fastapi_client.post("/works/OL123W/bookshelves.json", data={"bookshelf_id": "1"})

        assert response.status_code == 401

    @pytest.mark.parametrize("path", ["/works/OLnot-a-numberW/bookshelves.json", "/works/OL0W/bookshelves.json"])
    def test_post_rejects_invalid_work_id(self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, path: str):
        response = fastapi_client.post(path, data={"bookshelf_id": "1"})

        assert response.status_code == 422

    @pytest.mark.parametrize("edition_id", ["bad", "/works/OL42W", "/books/not-a-number"])
    def test_post_rejects_malformed_edition_id(self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, edition_id: str):
        response = fastapi_client.post("/works/OL123W/bookshelves.json", data={"bookshelf_id": "1", "edition_id": edition_id})

        assert response.status_code == 422
