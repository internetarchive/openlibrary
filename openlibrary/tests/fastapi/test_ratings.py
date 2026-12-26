"""Tests for the FastAPI ratings endpoints."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

import pytest

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

    from openlibrary.fastapi.auth import AuthenticatedUser


@pytest.fixture
def mock_ratings_model():
    """Prevent real DB calls for Ratings methods."""
    with (
        patch("openlibrary.core.ratings.Ratings.add", new_callable=AsyncMock) as add_mock,
        patch("openlibrary.core.ratings.Ratings.remove", new_callable=AsyncMock) as remove_mock,
    ):
        yield add_mock, remove_mock


class TestRatingsEndpoints:
    def test_get_ratings_returns_summary(self, fastapi_client: TestClient):
        expected = {
            "summary": {
                "average": 4.5,
                "count": 2,
                "sortable": 4.2,
            },
            "counts": {
                "1": 0,
                "2": 0,
                "3": 0,
                "4": 1,
                "5": 1,
            },
        }

        with patch(
            "openlibrary.core.ratings.Ratings.get_work_ratings_summary",
            new_callable=AsyncMock,
            return_value={
                "ratings_average": 4.5,
                "ratings_sortable": 4.2,
                "ratings_count": 2,
                "ratings_count_1": 0,
                "ratings_count_2": 0,
                "ratings_count_3": 0,
                "ratings_count_4": 1,
                "ratings_count_5": 1,
            },
        ) as mock_summary:
            response = fastapi_client.get("/works/OL123W/ratings.json")

        assert response.status_code == 200
        assert response.json() == expected
        mock_summary.assert_awaited_once_with(123)

    def test_get_ratings_does_not_inject_sortable_for_empty_summary(self, fastapi_client: TestClient):
        expected = {
            "summary": {
                "average": None,
                "count": 0,
            },
            "counts": {
                "1": 0,
                "2": 0,
                "3": 0,
                "4": 0,
                "5": 0,
            },
        }

        with patch("openlibrary.core.ratings.Ratings.get_work_ratings_summary", new_callable=AsyncMock, return_value=None):
            response = fastapi_client.get("/works/OL123W/ratings.json")

        assert response.status_code == 200
        assert response.json() == expected

    def test_post_ratings_adds_rating(self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, mock_ratings_model):
        add_mock, remove_mock = mock_ratings_model
        response = fastapi_client.post(
            "/works/OL123W/ratings.json",
            data={"rating": "5", "edition_id": "/books/OL42M"},
        )

        assert response.status_code == 200
        assert response.json() == {"success": "rating added"}
        add_mock.assert_awaited_once_with(
            username="testuser",
            work_id=123,
            rating=5,
            edition_id=42,
        )
        remove_mock.assert_not_awaited()

    def test_post_ratings_removes_rating_when_rating_is_missing(self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, mock_ratings_model):
        add_mock, remove_mock = mock_ratings_model
        response = fastapi_client.post("/works/OL123W/ratings.json", data={})

        assert response.status_code == 200
        assert response.json() == {"success": "removed rating"}
        remove_mock.assert_awaited_once_with("testuser", 123)
        add_mock.assert_not_awaited()

    def test_post_ratings_requires_authentication(self, fastapi_client: TestClient):
        response = fastapi_client.post("/works/OL123W/ratings.json", data={"rating": "4"})

        assert response.status_code == 401

    @pytest.mark.parametrize("invalid_rating", [0, 6, 10, -1, "abc"])
    def test_post_ratings_invalid_rating_returns_422(self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, invalid_rating):
        response = fastapi_client.post("/works/OL123W/ratings.json", data={"rating": invalid_rating})

        assert response.status_code == 422

    def test_post_ratings_accepts_bare_edition_olid(
        self,
        fastapi_client: TestClient,
        mock_authenticated_user: AuthenticatedUser,
        mock_ratings_model,
    ):
        add_mock, remove_mock = mock_ratings_model
        response = fastapi_client.post(
            "/works/OL123W/ratings.json",
            data={"rating": "5", "edition_id": "OL42M"},
        )

        assert response.status_code == 200
        assert response.json() == {"success": "rating added"}
        add_mock.assert_awaited_once_with(
            username="testuser",
            work_id=123,
            rating=5,
            edition_id=42,
        )
        remove_mock.assert_not_awaited()

    @pytest.mark.parametrize(
        "invalid_edition_id",
        ["bad", "/books/not-a-number", "OL", "/", "OL123W", "/works/OL123W"],
    )
    def test_post_ratings_invalid_edition_id_returns_422(
        self,
        fastapi_client: TestClient,
        mock_authenticated_user: AuthenticatedUser,
        invalid_edition_id,
    ):
        response = fastapi_client.post(
            "/works/OL123W/ratings.json",
            data={"rating": "4", "edition_id": invalid_edition_id},
        )

        assert response.status_code == 422
