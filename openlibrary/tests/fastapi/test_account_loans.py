"""Tests for the FastAPI account loan endpoints."""

from __future__ import annotations

import builtins
import json
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, Mock, patch

import pytest
import web

from openlibrary.core.lending import get_loan_history_data
from openlibrary.core.waitinglist import WaitingLoan
from openlibrary.plugins.upstream import account as legacy_account

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

    from openlibrary.fastapi.auth import AuthenticatedUser


class FakeLegacyUser(dict):
    def __init__(self, username: str = "testuser"):
        key = f"/people/{username}"
        super().__init__(key=key)
        self.key = key


class FakeEdition:
    def dict(self) -> builtins.dict[str, str]:
        return {"key": "/books/OL1M", "title": "Serialized Edition"}


class TestAccountLoansJson:
    @pytest.mark.parametrize("path", ["/account/loans.json", "/account/loan-history.json"])
    def test_json_endpoints_return_401_when_unauthenticated(self, fastapi_client: TestClient, path: str):
        response = fastapi_client.get(path)

        assert response.status_code == 401

    def test_loans_json_returns_cached_loans_and_waiting_lists(self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser):
        legacy_user = FakeLegacyUser()
        loans = [{"book": "/books/OL1M", "ocaid": "test_ocaid"}]
        waiting = [WaitingLoan({"identifier": "other_ocaid", "position": 3, "wl_size": 7, "status": "waiting"})]

        with (
            patch("openlibrary.fastapi.account.accounts.get_current_user", return_value=legacy_user),
            patch("openlibrary.plugins.upstream.account.lending.get_cached_loans_of_user", return_value=loans) as get_loans,
            patch("openlibrary.plugins.upstream.account.lending.get_cached_user_waiting_loans", return_value=waiting) as get_waiting,
            patch("openlibrary.plugins.upstream.account.lending.get_loans_of_user") as get_fresh_loans,
        ):
            response = fastapi_client.get("/account/loans.json")

        assert response.status_code == 200
        assert response.headers["content-type"] == "application/json"
        assert response.json() == {"loans": loans, "waiting": [{"identifier": "other_ocaid", "position": 3, "wl_size": 7, "status": "waiting"}]}
        get_loans.assert_called_once_with(legacy_user.key)
        get_waiting.assert_called_once_with(legacy_user.key)
        get_fresh_loans.assert_not_called()

    @pytest.mark.parametrize(
        ("path", "page"),
        [
            ("/account/loan-history.json", 1),
            ("/account/loan-history.json?page=2", 2),
        ],
    )
    def test_loan_history_json_serializes_docs_and_forwards_page(
        self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, path: str, page: int
    ):
        legacy_user = FakeLegacyUser()
        loan_history_data = {
            "docs": [{"key": "/books/OL2M", "title": "Raw dict"}, FakeEdition()],
            "show_next": True,
            "limit": 25,
            "page": page,
        }

        with (
            patch("openlibrary.fastapi.account.accounts.get_current_user", return_value=legacy_user),
            patch("openlibrary.plugins.upstream.account.MyBooksTemplate", return_value=MagicMock()),
            patch("openlibrary.plugins.upstream.account.get_loan_history_data", return_value=loan_history_data) as get_data,
        ):
            response = fastapi_client.get(path)

        assert response.status_code == 200
        assert response.json() == {
            "loans_history": {
                "docs": [
                    {"key": "/books/OL2M", "title": "Raw dict"},
                    {"key": "/books/OL1M", "title": "Serialized Edition"},
                ],
                "show_next": True,
                "limit": 25,
                "page": page,
            }
        }
        assert get_data.called
        assert get_data.call_args.kwargs["page"] == page

    def test_loan_history_json_passes_request_s3_cookie(self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser):
        """Regression for #13959: the route used to 500 with
        AttributeError: 'ThreadedDict' object has no attribute 'env' because
        get_loan_history_data() read web.cookies() on a FastAPI worker thread."""
        response = MagicMock()
        response.json.return_value = {"history": {"items": []}}

        with (
            patch("openlibrary.fastapi.account.accounts.get_current_user", return_value=FakeLegacyUser()),
            patch("openlibrary.core.lending.OpenLibraryAccount.get_by_username", return_value=MagicMock()),
            patch("openlibrary.core.lending.parse_s3_cookie", return_value={"access": "a", "secret": "s"}) as parse_s3_cookie,
            patch("openlibrary.core.lending.s3_loan_api", return_value=response),
            patch("openlibrary.core.lending.get_items_and_add_availability", return_value={}),
        ):
            fastapi_client.cookies.set("s3", "a%3As")
            result = fastapi_client.get("/account/loan-history.json")

        assert result.status_code == 200
        assert result.json() == {"loans_history": {"docs": [], "show_next": False, "limit": 25, "page": 1}}
        parse_s3_cookie.assert_called_once_with("a%3As")

    def test_loan_history_json_returns_404_when_account_missing(self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser):
        with (
            patch("openlibrary.fastapi.account.accounts.get_current_user", return_value=FakeLegacyUser()),
            patch("openlibrary.core.lending.OpenLibraryAccount.get_by_username", return_value=None),
        ):
            result = fastapi_client.get("/account/loan-history.json")

        assert result.status_code == 404

    def test_loan_history_json_rejects_invalid_page(self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser):
        response = fastapi_client.get("/account/loan-history.json?page=0")

        assert response.status_code == 422

    @pytest.mark.parametrize(
        ("endpoint", "helper_path"),
        [
            ("/account/loans.json", "openlibrary.fastapi.account.legacy_account.get_account_loans_json"),
            ("/account/loan-history.json", "openlibrary.fastapi.account.legacy_account.get_account_loan_history_json"),
        ],
    )
    @pytest.mark.usefixtures("local_dev")
    def test_local_dev_returns_503_with_helpful_message(
        self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, endpoint: str, helper_path: str
    ):
        legacy_user = FakeLegacyUser()

        with (
            patch("openlibrary.fastapi.account.accounts.get_current_user", return_value=legacy_user),
            patch(helper_path, side_effect=ConnectionError("Unable to reach archive.org")),
        ):
            response = fastapi_client.get(endpoint)

        assert response.status_code == 503
        assert "production Internet Archive" in response.json()["detail"]

    def test_legacy_and_fastapi_loans_json_match_shared_helper_response(
        self, fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, monkeypatch: pytest.MonkeyPatch
    ):
        legacy_user = FakeLegacyUser()
        expected = {"loans": [{"book": "/books/OL1M", "ocaid": "test_ocaid"}], "waiting": []}
        site = Mock()
        site.get_user.return_value = legacy_user
        web.ctx.headers = []
        monkeypatch.setattr(web.ctx, "site", site, raising=False)

        with (
            patch("openlibrary.plugins.upstream.account.accounts.get_current_user", return_value=legacy_user),
            patch("openlibrary.plugins.upstream.account.get_account_loans_json", return_value=expected),
            pytest.deprecated_call(match="migrated to fastapi"),
        ):
            legacy_response = legacy_account.account_loans_json().GET()  # ty: ignore[deprecated]

        with (
            patch("openlibrary.fastapi.account.accounts.get_current_user", return_value=legacy_user),
            patch("openlibrary.fastapi.account.legacy_account.get_account_loans_json", return_value=expected),
        ):
            fastapi_response = fastapi_client.get("/account/loans.json")

        assert fastapi_response.status_code == 200
        assert fastapi_response.json() == json.loads(legacy_response.rawtext)

    @pytest.mark.parametrize(
        "mock_response_val",
        [
            {},
            {"history": None},
            {"history": {"items": None}},
        ],
    )
    def test_get_loan_history_data_handles_missing_or_null_history(self, mock_response_val: dict[str, Any]):
        mock_account = MagicMock()

        mock_response = MagicMock()
        mock_response.json.return_value = mock_response_val

        with (
            patch("openlibrary.core.lending.OpenLibraryAccount.get_by_username", return_value=mock_account),
            patch("openlibrary.core.lending.parse_s3_cookie", return_value={"access": "acc", "secret": "sec"}),
            patch("openlibrary.core.lending.s3_loan_api", return_value=mock_response) as mock_s3_loan_api,
            patch("openlibrary.core.lending.get_items_and_add_availability", return_value={}) as mock_availability,
        ):
            result = get_loan_history_data(username="testuser", page=1, s3_cookie="irrelevant")

            assert result == {
                "docs": [],
                "show_next": False,
                "limit": 25,
                "page": 1,
            }
            mock_s3_loan_api.assert_called_once()
            mock_availability.assert_called_once_with(ocaids=[])
