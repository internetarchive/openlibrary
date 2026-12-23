"""Tests for POST /authors/merge.json (FastAPI merge_authors_json endpoint)."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from infogami.infobase.client import ClientException
from openlibrary.fastapi.auth import AuthenticatedUser
from openlibrary.utils.request_context import RequestContextVars, req_context, site

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

    from openlibrary.fastapi.auth import AuthenticatedUser


@pytest.fixture(autouse=True)
def _setup_request_context():
    """Set ContextVars so require_librarian -> get_current_user() works."""
    site.set(MagicMock())
    req_context.set(
        RequestContextVars(
            x_forwarded_for=None,
            user_agent=None,
            lang="en",
            solr_editions=True,
            print_disabled=False,
        )
    )


@pytest.fixture
def mock_user_factory(monkeypatch: pytest.MonkeyPatch):
    """Factory fixture to create and mock users with configurable roles.

    Usage:
        mock_user_factory(is_admin=True)
    """

    def create_user(
        is_admin: bool = False,
        is_librarian: bool = False,
        is_super_librarian: bool = False,
    ):
        user = MagicMock()
        user.is_librarian_or_higher.return_value = is_admin or is_librarian or is_super_librarian
        # Super-librarian gate (admins are super-librarian-or-higher too).
        user.is_super_librarian_or_higher.return_value = is_admin or is_super_librarian
        monkeypatch.setattr(
            "openlibrary.fastapi.auth.get_current_user",
            lambda: user,
        )
        return user

    return create_user


@pytest.fixture
def mock_merge_engine():
    """Mock the AuthorMergeEngine to avoid actual DB calls."""
    with patch(
        "openlibrary.fastapi.merge_authors.AuthorMergeEngine",
        autospec=True,
    ) as mock:
        instance = mock.return_value
        instance.merge.return_value = [
            {"key": "/authors/OL1A", "revision": 2},
        ]
        yield instance


@pytest.fixture
def mock_merge_queue_update():
    """Mock the async SQL-backed merge queue update."""
    with patch(
        "openlibrary.fastapi.merge_authors.perform_merge_update",
        autospec=True,
    ) as mock:
        yield mock


class TestMergeAuthorsJson:
    def test_merge_success(
        self,
        fastapi_client: TestClient,
        mock_authenticated_user: AuthenticatedUser,
        mock_user_factory,
        mock_merge_engine,
        mock_merge_queue_update,
    ):
        """Admin user can merge authors successfully."""
        mock_user_factory(is_admin=True)

        response = fastapi_client.post(
            "/authors/merge.json",
            json={
                "master": "/authors/OL1A",
                "duplicates": ["/authors/OL2A", "/authors/OL3A"],
                "comment": "merging duplicates",
            },
        )
        assert response.status_code == 200
        assert response.json() == [
            {"key": "/authors/OL1A", "revision": 2},
        ]
        mock_merge_engine.merge.assert_called_once_with(
            "/authors/OL1A",
            ["/authors/OL2A", "/authors/OL3A"],
        )
        mock_merge_queue_update.assert_called_once()

    def test_merge_success_with_mrid(
        self,
        fastapi_client: TestClient,
        mock_authenticated_user: AuthenticatedUser,
        mock_user_factory,
        mock_merge_engine,
        mock_merge_queue_update,
    ):
        """Admin user can merge authors with an existing merge request ID."""
        mock_user_factory(is_admin=True)

        response = fastapi_client.post(
            "/authors/merge.json",
            json={
                "master": "/authors/OL1A",
                "duplicates": ["/authors/OL2A"],
                "mrid": "123",
                "comment": "approving merge request",
            },
        )
        assert response.status_code == 200
        mock_merge_queue_update.assert_awaited_once_with(username="testuser", mrid=123, olids="", comment="approving merge request")

    def test_merge_invalid_mrid_returns_422_before_merging(
        self,
        fastapi_client: TestClient,
        mock_authenticated_user: AuthenticatedUser,
        mock_user_factory,
        mock_merge_engine,
        mock_merge_queue_update,
    ):
        """A non-numeric mrid is rejected before any authors are merged."""
        mock_user_factory(is_admin=True)

        response = fastapi_client.post(
            "/authors/merge.json",
            json={"master": "/authors/OL1A", "duplicates": ["/authors/OL2A"], "mrid": "abc"},
        )
        assert response.status_code == 422
        mock_merge_engine.merge.assert_not_called()
        mock_merge_queue_update.assert_not_called()

    def test_merge_success_without_mrid_creates_request(
        self,
        fastapi_client: TestClient,
        mock_authenticated_user: AuthenticatedUser,
        mock_user_factory,
        mock_merge_engine,
        mock_merge_queue_update,
    ):
        """When no mrid is provided, a new merge request record is created."""
        mock_user_factory(is_admin=True)

        response = fastapi_client.post(
            "/authors/merge.json",
            json={
                "master": "/authors/OL1A",
                "duplicates": ["/authors/OL2A"],
                "olids": "/authors/OL1A,/authors/OL2A",
            },
        )
        assert response.status_code == 200
        mock_merge_queue_update.assert_awaited_once_with(username="testuser", mrid=None, olids="/authors/OL1A,/authors/OL2A", comment=None)

    def test_merge_unauthenticated(self, fastapi_client: TestClient):
        """Unauthenticated request returns 401 (from require_authenticated_user)."""
        response = fastapi_client.post(
            "/authors/merge.json",
            json={
                "master": "/authors/OL1A",
                "duplicates": ["/authors/OL2A"],
            },
        )
        assert response.status_code == 401

    def test_merge_forbidden_non_librarian(
        self,
        fastapi_client: TestClient,
        mock_authenticated_user: AuthenticatedUser,
        mock_user_factory,
    ):
        """Regular user without librarian/admin role cannot merge authors."""
        mock_user_factory(
            is_admin=False,
            is_librarian=False,
            is_super_librarian=False,
        )

        response = fastapi_client.post(
            "/authors/merge.json",
            json={
                "master": "/authors/OL1A",
                "duplicates": ["/authors/OL2A"],
            },
        )
        assert response.status_code == 403

    def test_merge_forbidden_for_plain_librarian(
        self,
        fastapi_client: TestClient,
        mock_authenticated_user: AuthenticatedUser,
        mock_user_factory,
        mock_merge_engine,
        mock_merge_queue_update,
    ):
        """A plain librarian (not super-librarian/admin) cannot execute author merges.

        Regression test for GHSA-76ph-mjgc-3wrf (CWE-862): author merge execution
        must be gated on super-librarian-or-higher, mirroring the edition merge
        path. Plain librarians only *request* merges; they must not execute them.
        The call is rejected with 403 before the merge engine runs.
        """
        mock_user_factory(
            is_admin=False,
            is_librarian=True,
            is_super_librarian=False,
        )

        response = fastapi_client.post(
            "/authors/merge.json",
            json={
                "master": "/authors/OL1A",
                "duplicates": ["/authors/OL2A"],
            },
        )
        assert response.status_code == 403
        mock_merge_engine.merge.assert_not_called()
        mock_merge_queue_update.assert_not_called()

    def test_merge_allowed_for_super_librarian(
        self,
        fastapi_client: TestClient,
        mock_authenticated_user: AuthenticatedUser,
        mock_user_factory,
        mock_merge_engine,
        mock_merge_queue_update,
    ):
        """Super librarian can merge authors."""
        mock_user_factory(
            is_admin=False,
            is_librarian=False,
            is_super_librarian=True,
        )

        response = fastapi_client.post(
            "/authors/merge.json",
            json={
                "master": "/authors/OL1A",
                "duplicates": ["/authors/OL2A"],
            },
        )
        assert response.status_code == 200

    def test_merge_raises_400_on_client_exception(
        self,
        fastapi_client: TestClient,
        mock_authenticated_user: AuthenticatedUser,
        mock_user_factory,
        mock_merge_engine,
        mock_merge_queue_update,
    ):
        """ClientException from AuthorMergeEngine returns 400 with parsed error body."""
        mock_user_factory(is_admin=True)
        mock_merge_engine.merge.side_effect = ClientException(
            "400 Bad Request",
            "internal error",
            '{"error": "not_found", "message": "internal error"}',
        )
        response = fastapi_client.post(
            "/authors/merge.json",
            json={"master": "/authors/OL1A", "duplicates": ["/authors/OL999A"]},
        )
        assert response.status_code == 400
        assert response.json() == {"detail": {"error": "not_found", "message": "internal error"}}

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param({"master": "/authors/OL1A", "duplicates": ["/authors/"]}, id="empty-duplicate-key"),
            pytest.param({"master": "/authors/OL1A", "duplicates": ["/works/OL1W"]}, id="non-author-duplicate"),
            pytest.param({"master": "/authors/", "duplicates": ["/authors/OL2A"]}, id="empty-master-key"),
            pytest.param({"master": "/authors/OL1A", "duplicates": []}, id="no-duplicates"),
            pytest.param({"master": "/authors/OL1A", "duplicates": ["/authors/OL1A"]}, id="master-in-duplicates"),
        ],
    )
    def test_merge_rejects_bad_keys(
        self,
        fastapi_client: TestClient,
        mock_authenticated_user: AuthenticatedUser,
        mock_user_factory,
        mock_merge_engine,
        mock_merge_queue_update,
        body,
    ):
        """Bad keys are rejected before any redirect is saved, so a merge can't create /authors/."""
        mock_user_factory(is_admin=True)

        response = fastapi_client.post("/authors/merge.json", json=body)
        assert response.status_code == 422
        mock_merge_engine.merge.assert_not_called()
        mock_merge_queue_update.assert_not_called()
