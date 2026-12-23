"""Tests for the FastAPI list/series seeds endpoints."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from infogami.infobase.client import ClientException
from openlibrary.fastapi.auth import AuthenticatedUser

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

    from openlibrary.fastapi.auth import AuthenticatedUser

FAKE_SEEDS = {"entries": [{"url": "/works/OL123W", "type": "work"}], "size": 1}


class TestListSeedsGet:
    """Tests for GET seeds endpoints (public and user-specific)."""

    def test_get_list_seeds_public_success(self, fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr("openlibrary.fastapi.lists.get_list_seeds", lambda key: FAKE_SEEDS)
        response = fastapi_client.get("/lists/OL3L/seeds.json")
        assert response.status_code == 200
        assert response.json() == FAKE_SEEDS

    def test_get_series_seeds_public_success(self, fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr("openlibrary.fastapi.lists.get_list_seeds", lambda key: FAKE_SEEDS)
        response = fastapi_client.get("/series/OL3L/seeds.json")
        assert response.status_code == 200
        assert response.json() == FAKE_SEEDS

    def test_get_list_seeds_user_success(self, fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr("openlibrary.fastapi.lists.get_list_seeds", lambda key: FAKE_SEEDS)
        response = fastapi_client.get("/people/testuser/lists/OL3L/seeds.json")
        assert response.status_code == 200
        assert response.json() == FAKE_SEEDS

    def test_get_series_seeds_user_success(self, fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr("openlibrary.fastapi.lists.get_list_seeds", lambda key: FAKE_SEEDS)
        response = fastapi_client.get("/people/testuser/series/OL3L/seeds.json")
        assert response.status_code == 200
        assert response.json() == FAKE_SEEDS

    def test_get_list_seeds_not_found(self, fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr("openlibrary.fastapi.lists.get_list_seeds", lambda key: None)
        response = fastapi_client.get("/lists/OL999999L/seeds.json")
        assert response.status_code == 404
        assert response.json() == {"detail": "List or Series not found"}


class TestListSeedsPost:
    """Tests for POST seeds endpoints."""

    def test_post_seeds_unauthorized(self, fastapi_client: TestClient):
        """Unauthenticated requests to mutate seeds should be rejected."""
        response = fastapi_client.post("/lists/OL3L/seeds.json", json={"add": ["/works/OL123W"], "remove": []})
        assert response.status_code == 401

    @pytest.mark.parametrize(
        ("url", "payload"),
        [
            ("/lists/OL3L/seeds.json", {"add": ["/works/OL123W"], "remove": []}),
            (
                "/people/testuser/lists/OL3L/seeds.json",
                {"add": ["/works/OL123W"], "remove": ["/works/OL456W"]},
            ),
            ("/series/OL3L/seeds.json", {"add": ["/works/OL123W"], "remove": []}),
        ],
    )
    def test_post_seeds_success(self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, url: str, payload: dict[str, Any]):
        """Authenticated user with write access can update seeds on any route."""
        expected = {"status": "ok"}

        with (
            patch("openlibrary.fastapi.lists.site") as mock_site_context,
            patch(
                "openlibrary.fastapi.lists._process_seeds_update",
                return_value=expected,
            ) as mock_process,
        ):
            mock_list = MagicMock()
            mock_site = MagicMock()
            mock_site.get.return_value = mock_list
            mock_site.can_write.return_value = True
            mock_site_context.get.return_value = mock_site

            response = fastapi_client.post(url, json=payload)

        assert response.status_code == 200
        assert response.json() == expected
        mock_process.assert_called_once()

    def test_post_seeds_list_not_found(self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser):
        """POST to a non-existent list should return 404."""
        with patch("openlibrary.fastapi.lists.site") as mock_site_context:
            mock_site = MagicMock()
            mock_site.get.return_value = None
            mock_site_context.get.return_value = mock_site

            response = fastapi_client.post("/lists/OL999L/seeds.json", json={"add": [], "remove": []})

        assert response.status_code == 404
        assert response.json() == {"detail": "List or Series not found"}

    def test_post_seeds_forbidden(self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser):
        """Authenticated user without write access should receive 403."""
        with patch("openlibrary.fastapi.lists.site") as mock_site_context:
            mock_list = MagicMock()
            mock_site = MagicMock()
            mock_site.get.return_value = mock_list
            mock_site.can_write.return_value = False
            mock_site_context.get.return_value = mock_site

            response = fastapi_client.post("/lists/OL3L/seeds.json", json={"add": [], "remove": []})

        assert response.status_code == 403
        assert response.json() == {"detail": "Permission denied."}

    @pytest.mark.parametrize(
        ("status", "error_json", "expected_detail"),
        [
            # Concurrent edits surface Infobase's conflict response, not a 500.
            ("409 Conflict", '{"error":"conflict"}', '{"error":"conflict"}'),
            # In-process Infobase puts raw exception text in a 500; it must not reach the client.
            ("500 Internal Server Error", '{"error": "unknown", "message": "psycopg2 secret detail"}', "Internal error."),
        ],
    )
    def test_post_seeds_infobase_error(
        self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, status: str, error_json: str, expected_detail: str
    ):
        with (
            patch("openlibrary.fastapi.lists.site") as mock_site_context,
            patch("openlibrary.fastapi.lists._process_seeds_update", side_effect=ClientException(status, "msg", error_json)),
        ):
            mock_site = MagicMock()
            mock_site.can_write.return_value = True
            mock_site_context.get.return_value = mock_site

            response = fastapi_client.post("/lists/OL3L/seeds.json", json={"add": [], "remove": []})

        assert response.status_code == int(status.split(maxsplit=1)[0])
        assert response.json() == {"detail": expected_detail}

    @pytest.mark.parametrize("add", [["OL1X"], ["fooW"], ["/works/OL1W", "OL1X"]])
    def test_post_seeds_invalid_olid_returns_bad_request(self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, add: list[Any]):
        with patch("openlibrary.fastapi.lists.site") as mock_site_context:
            mock_list = MagicMock()
            mock_site = MagicMock()
            mock_site.get.return_value = mock_list
            mock_site.can_write.return_value = True
            mock_site_context.get.return_value = mock_site

            response = fastapi_client.post("/lists/OL3L/seeds.json", json={"add": add, "remove": []})

        assert response.status_code == 400
        assert response.json() == {"detail": f"Invalid olid: {add[-1]}"}
        mock_list.add_seed.assert_not_called()
        mock_list._save.assert_not_called()
