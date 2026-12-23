"""`GET /internal/account/migration` on FastAPI: relink or create the archive.org account for an OL account."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast
from unittest.mock import MagicMock, patch

import pytest
import web
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openlibrary.accounts import InternetArchiveAccount
from openlibrary.fastapi.shared.dependencies import get_client_ip

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

_CLIENT_IP = "203.0.113.7"
_KEY = "test-key"


@pytest.fixture(autouse=True)
def _client_ip(fastapi_client: TestClient):
    """The bare test app has no middleware to set req_context, which get_client_ip reads."""
    # TestClient.app is typed as a bare ASGI app.
    cast(FastAPI, fastapi_client.app).dependency_overrides[get_client_ip] = lambda: _CLIENT_IP
    yield
    cast(FastAPI, fastapi_client.app).dependency_overrides.pop(get_client_ip, None)


@pytest.fixture(autouse=True)
def _api_key():
    with patch("openlibrary.fastapi.account.lending.config_internal_tests_api_key", _KEY):
        yield


def _account(*, username="testuser", email="Test@Example.com", itemname=None):
    account = MagicMock()
    account.username = username
    account.email = email
    account.itemname = itemname
    account.displayname = "Test User"
    return account


def _get(client: TestClient, **params):
    return client.get("/internal/account/migration", params={**params, "key": _KEY})


def test_wrong_key_is_rejected_without_a_lookup(fastapi_client: TestClient):
    with patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_username") as get_by_username:
        response = fastapi_client.get("/internal/account/migration", params={"username": "testuser", "key": "wrong"})

    assert response.status_code == 200
    assert response.json() == {"error": "Authentication failed for private API"}
    get_by_username.assert_not_called()


def test_an_already_linked_account_reports_the_link(fastapi_client: TestClient):
    account = _account(itemname="@testuser")
    with patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_username", return_value=account):
        response = _get(fastapi_client, username="testuser")

    assert response.status_code == 200
    assert response.json() == {
        "status": "link-exists",
        "username": "testuser",
        "itemname": "@testuser",
        "email": "test@example.com",
    }
    account.link.assert_not_called()


def test_an_unlinked_account_is_linked_to_its_existing_archive_org_account(fastapi_client: TestClient):
    account = _account()
    ia_account = InternetArchiveAccount(itemname="@testuser", email="test@example.com")
    with (
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_username", return_value=account),
        patch("openlibrary.fastapi.account.InternetArchiveAccount.get", return_value=ia_account),
    ):
        response = _get(fastapi_client, username="testuser")

    assert response.status_code == 200
    assert response.json() == {
        "username": "testuser",
        "status": "link-found",
        "itemname": "@testuser",
        "ol-itemname": None,
        "email": "test@example.com",
        "ia": {"itemname": "@testuser", "email": "test@example.com"},
    }
    account.link.assert_called_once_with("@testuser")


def test_an_account_without_an_archive_org_account_gets_one_created(fastapi_client: TestClient):
    account = _account()
    ia_account = InternetArchiveAccount(itemname="@newitem", email="Test@Example.com")
    with (
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email", return_value=account),
        patch("openlibrary.fastapi.account.InternetArchiveAccount.get", return_value=None),
        patch("openlibrary.fastapi.account.OpenLibraryAccount.generate_random_password", return_value="random-password"),
        patch("openlibrary.fastapi.account.InternetArchiveAccount.create", return_value=ia_account) as create,
    ):
        response = _get(fastapi_client, email="Test@Example.com")

    assert response.status_code == 200
    assert response.json() == {
        "username": "testuser",
        "email": "Test@Example.com",
        "itemname": "@newitem",
        "password": "random-password",
        "status": "link-created",
    }
    create.assert_called_once_with(
        "testuser",
        "Test@Example.com",
        "random-password",
        verified=True,
        retries=3,
    )


def test_username_wins_when_both_are_given(fastapi_client: TestClient):
    account = _account(itemname="@testuser")
    with (
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_username", return_value=account) as get_by_username,
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email") as get_by_email,
    ):
        response = _get(fastapi_client, username="testuser", email="Test@Example.com")

    assert response.status_code == 200
    get_by_username.assert_called_once_with("testuser")
    get_by_email.assert_not_called()


def test_a_request_without_a_username_or_email_is_rejected(fastapi_client: TestClient):
    with (
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_username") as get_by_username,
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email") as get_by_email,
    ):
        response = _get(fastapi_client)

    assert response.status_code == 400
    assert response.json() == {"error": "missing_fields"}
    get_by_username.assert_not_called()
    get_by_email.assert_not_called()


def test_a_lookup_error_answers_bad_account(fastapi_client: TestClient):
    with patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_username", side_effect=Exception("boom")):
        response = _get(fastapi_client, username="testuser")

    assert response.status_code == 200
    assert response.json() == {"error": "bad-account"}


def test_an_unknown_account_answers_an_empty_body(fastapi_client: TestClient):
    with patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email", return_value=None):
        response = _get(fastapi_client, email="nobody@example.com")

    assert response.status_code == 200
    assert response.content == b""


def test_linking_records_the_client_ip_for_the_infobase_write(fastapi_client: TestClient):
    seen = {}
    account = _account()

    def fake_link(itemname):
        seen["ip"] = web.ctx.get("ip")

    account.link.side_effect = fake_link
    ia_account = InternetArchiveAccount(itemname="@testuser", email="test@example.com")
    with (
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_username", return_value=account),
        patch("openlibrary.fastapi.account.InternetArchiveAccount.get", return_value=ia_account),
    ):
        response = _get(fastapi_client, username="testuser")

    assert response.status_code == 200
    assert seen["ip"] == _CLIENT_IP
