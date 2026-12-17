"""`/account/validate` on FastAPI: the signup form's availability checks."""

from unittest.mock import MagicMock

import pytest
import requests

from openlibrary.fastapi import account as fastapi_account


@pytest.fixture
def accounts(monkeypatch):
    """Replace the Open Library and Internet Archive lookups with mocks that find nothing."""
    ol = MagicMock(get_by_username=MagicMock(return_value=None), get_by_email=MagicMock(return_value=None))
    ia = MagicMock(get=MagicMock(return_value=None))
    monkeypatch.setattr(fastapi_account, "OpenLibraryAccount", ol)
    monkeypatch.setattr(fastapi_account, "InternetArchiveAccount", ia)
    return ol, ia


@pytest.fixture
def ia_metadata(monkeypatch):
    """A fake archive.org metadata call for usernames in the returned ``taken`` set."""
    taken = set()

    def get(url: str):
        username = url.removeprefix("https://archive.org/metadata/@")
        return MagicMock(status_code=200, json=lambda: {"itemname": f"@{username}"} if username in taken else {})

    mock = MagicMock(side_effect=get)
    monkeypatch.setattr(fastapi_account.requests, "get", mock)
    return taken, mock


def test_no_parameters_checks_nothing(fastapi_client, accounts):
    ol, ia = accounts

    response = fastapi_client.get("/account/validate")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"email": None, "username": None}
    ol.get_by_email.assert_not_called()
    ol.get_by_username.assert_not_called()
    ia.get.assert_not_called()


def test_an_available_email_and_username_are_null(fastapi_client, accounts, ia_metadata):
    _, get = ia_metadata

    response = fastapi_client.get("/account/validate", params={"email": "new@example.org", "username": "newuser"})

    assert response.status_code == 200
    assert response.json() == {"email": None, "username": None}
    get.assert_called_once_with("https://archive.org/metadata/@newuser")


def test_a_registered_open_library_email(fastapi_client, accounts):
    ol, ia = accounts
    ol.get_by_email.return_value = MagicMock()

    response = fastapi_client.get("/account/validate", params={"email": "old@example.org"})

    assert response.json() == {"email": "Email already registered", "username": None}
    ia.get.assert_not_called()


def test_an_email_with_an_archive_org_account(fastapi_client, accounts):
    _, ia = accounts
    ia.get.return_value = MagicMock()

    response = fastapi_client.get("/account/validate", params={"email": "old@example.org"})

    assert response.json() == {"email": "An Internet Archive account already exists with this email", "username": None}
    ia.get.assert_called_once_with(email="old@example.org")


def test_a_username_registered_on_open_library(fastapi_client, accounts, ia_metadata):
    ol, _ = accounts
    ol.get_by_username.return_value = MagicMock()
    _, get = ia_metadata

    response = fastapi_client.get("/account/validate", params={"username": "olduser"})

    assert response.json() == {"email": None, "username": "Username unavailable"}
    get.assert_not_called()


def test_a_username_registered_on_archive_org(fastapi_client, accounts, ia_metadata):
    taken, get = ia_metadata
    taken.add("olduser")

    response = fastapi_client.get("/account/validate", params={"username": "olduser"})

    assert response.json() == {"email": None, "username": "Username unavailable"}
    get.assert_called_once_with("https://archive.org/metadata/@olduser")


def test_a_failed_archive_org_check_leaves_the_username_available(fastapi_client, accounts, monkeypatch):
    monkeypatch.setattr(fastapi_account.requests, "get", MagicMock(side_effect=requests.ConnectionError))

    response = fastapi_client.get("/account/validate", params={"username": "someuser"})

    assert response.status_code == 200
    assert response.json() == {"email": None, "username": None}


def test_an_empty_email_is_still_checked(fastapi_client, accounts):
    """web.py checked a parameter whenever it was present, even empty."""
    ol, _ = accounts
    ol.get_by_email.return_value = MagicMock()

    response = fastapi_client.get("/account/validate?email=")

    assert response.json() == {"email": "Email already registered", "username": None}
    ol.get_by_email.assert_called_once_with("")


def test_only_the_given_field_is_checked(fastapi_client, accounts, ia_metadata):
    _, get = ia_metadata

    response = fastapi_client.get("/account/validate", params={"email": "new@example.org"})

    assert response.json() == {"email": None, "username": None}
    get.assert_not_called()


def test_the_json_suffix_answers_the_same(fastapi_client, accounts):
    """web.py served /account/validate.json as well, by stripping the format suffix."""
    response = fastapi_client.get("/account/validate.json", params={"email": "new@example.org"})

    assert response.status_code == 200
    assert response.json() == {"email": None, "username": None}


def test_a_repeated_parameter_keeps_its_last_value(fastapi_client, accounts):
    """web.py's web.input() kept the last repeated value."""
    ol, _ = accounts

    response = fastapi_client.get("/account/validate?email=first@example.org&email=last@example.org")

    assert response.status_code == 200
    ol.get_by_email.assert_called_once_with("last@example.org")
