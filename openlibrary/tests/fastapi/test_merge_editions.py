"""Tests for POST /books/merge.json (FastAPI merge_editions_json endpoint, #14774)."""

from unittest.mock import MagicMock, patch

import pytest

from openlibrary.utils.request_context import RequestContextVars, req_context, site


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
def mock_user_factory(monkeypatch):
    """Mock the user seen by both the librarian dependency and the endpoint's
    super-librarian check."""

    def create_user(is_librarian: bool = False, is_super_librarian: bool = False):
        user = MagicMock()
        user.is_librarian_or_higher.return_value = is_librarian or is_super_librarian
        user.is_super_librarian_or_higher.return_value = is_super_librarian
        monkeypatch.setattr("openlibrary.fastapi.auth.get_current_user", lambda: user)
        monkeypatch.setattr("openlibrary.fastapi.merge_editions.get_current_user", lambda: user)
        return user

    return create_user


@pytest.fixture
def mock_resolve():
    """Pass the master/duplicates through validation unchanged."""
    with patch(
        "openlibrary.fastapi.merge_editions.resolve_edition_merge",
        side_effect=lambda master, duplicates: (master, duplicates),
    ) as mock:
        yield mock


@pytest.fixture
def mock_merge_engine():
    with patch("openlibrary.fastapi.merge_editions.get_edition_merge_engine", autospec=True) as mock:
        instance = mock.return_value
        instance.merge.return_value = [{"key": "/books/OL1M", "revision": 2}]
        yield instance


@pytest.fixture
def mock_record():
    with patch("openlibrary.fastapi.merge_editions.record_edition_merge", autospec=True) as mock:
        yield mock


class TestMergeEditionsJson:
    def test_super_librarian_merge_success(self, fastapi_client, mock_authenticated_user, mock_user_factory, mock_resolve, mock_merge_engine, mock_record):
        mock_user_factory(is_super_librarian=True)
        response = fastapi_client.post(
            "/books/merge.json",
            json={"master": "/books/OL1M", "duplicates": ["/books/OL2M"], "olids": "OL1M,OL2M", "comment": "dupes"},
        )
        assert response.status_code == 200
        assert response.json() == [{"key": "/books/OL1M", "revision": 2}]
        mock_merge_engine.merge.assert_called_once_with("/books/OL1M", ["/books/OL2M"])
        mock_record.assert_called_once_with("testuser", None, ["OL1M", "OL2M"], "dupes")

    def test_super_librarian_merge_with_mrid(self, fastapi_client, mock_authenticated_user, mock_user_factory, mock_resolve, mock_merge_engine, mock_record):
        mock_user_factory(is_super_librarian=True)
        response = fastapi_client.post(
            "/books/merge.json",
            json={"master": "/books/OL1M", "duplicates": ["/books/OL2M"], "mrid": "42", "comment": "approve"},
        )
        assert response.status_code == 200
        # mrid is applied; olids fall back to the keys when the body omits them.
        mock_record.assert_called_once_with("testuser", 42, ["OL1M", "OL2M"], "approve")

    def test_forged_olids_in_body_are_ignored(self, fastapi_client, mock_authenticated_user, mock_user_factory, mock_resolve, mock_merge_engine, mock_record):
        # The queue record must come from the resolved keys, never the request body,
        # so a mismatched olids can't make the recorded MR list editions not merged.
        mock_user_factory(is_super_librarian=True)
        response = fastapi_client.post(
            "/books/merge.json",
            json={"master": "/books/OL1M", "duplicates": ["/books/OL2M"], "olids": "OL999M,OL888M"},
        )
        assert response.status_code == 200
        mock_record.assert_called_once_with("testuser", None, ["OL1M", "OL2M"], None)

    def test_librarian_cannot_execute(self, fastapi_client, mock_authenticated_user, mock_user_factory, mock_merge_engine, mock_record):
        # A plain librarian may request but not execute a merge.
        mock_user_factory(is_librarian=True, is_super_librarian=False)
        response = fastapi_client.post(
            "/books/merge.json",
            json={"master": "/books/OL1M", "duplicates": ["/books/OL2M"]},
        )
        assert response.status_code == 403
        mock_merge_engine.merge.assert_not_called()
        mock_record.assert_not_called()

    def test_non_librarian_forbidden(self, fastapi_client, mock_authenticated_user, mock_user_factory):
        mock_user_factory(is_librarian=False, is_super_librarian=False)
        response = fastapi_client.post(
            "/books/merge.json",
            json={"master": "/books/OL1M", "duplicates": ["/books/OL2M"]},
        )
        assert response.status_code == 403

    def test_unauthenticated(self, fastapi_client):
        response = fastapi_client.post(
            "/books/merge.json",
            json={"master": "/books/OL1M", "duplicates": ["/books/OL2M"]},
        )
        assert response.status_code == 401

    def test_invalid_merge_returns_400(self, fastapi_client, mock_authenticated_user, mock_user_factory, mock_merge_engine, mock_record):
        mock_user_factory(is_super_librarian=True)
        with patch(
            "openlibrary.fastapi.merge_editions.resolve_edition_merge",
            side_effect=ValueError("/books/OL1M is not an edition"),
        ):
            response = fastapi_client.post(
                "/books/merge.json",
                json={"master": "/books/OL1M", "duplicates": ["/books/OL2M"]},
            )
        assert response.status_code == 400
        assert response.json() == {"detail": "/books/OL1M is not an edition"}
        mock_merge_engine.merge.assert_not_called()
        mock_record.assert_not_called()
