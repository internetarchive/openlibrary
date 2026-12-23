"""`/account/validate` on FastAPI: the signup form's availability checks."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import httpx2
import pytest
from fastapi.testclient import TestClient

from openlibrary.core import ia
from openlibrary.fastapi import account as fastapi_account

if TYPE_CHECKING:
    from fastapi.testclient import TestClient


@pytest.fixture
def accounts(monkeypatch: pytest.MonkeyPatch):
    """Replace the Open Library and Internet Archive lookups with mocks that find nothing."""
    ol = MagicMock(get_by_username=MagicMock(return_value=None), get_by_email=MagicMock(return_value=None))
    ia = MagicMock(get=MagicMock(return_value=None))
    monkeypatch.setattr(fastapi_account, "OpenLibraryAccount", ol)
    monkeypatch.setattr(fastapi_account, "InternetArchiveAccount", ia)
    return ol, ia


def mock_archive_org(monkeypatch: pytest.MonkeyPatch, handler) -> list[httpx2.Request]:
    """Answer ``ia.get_async_session()`` requests with ``handler``; returns the requests sent to it."""
    sent: list[httpx2.Request] = []

    def record(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return handler(request)

    monkeypatch.setattr(ia, "get_async_session", lambda: httpx2.AsyncClient(transport=httpx2.MockTransport(record)))
    return sent


@pytest.fixture
def ia_metadata(monkeypatch: pytest.MonkeyPatch):
    """A fake archive.org metadata API that knows the usernames in the returned ``taken`` set."""
    taken: set[str] = set()

    def handler(request: httpx2.Request) -> httpx2.Response:
        username = request.url.path.removeprefix("/metadata/@")
        return httpx2.Response(200, json={"itemname": f"@{username}"} if username in taken else {})

    return taken, mock_archive_org(monkeypatch, handler)


def test_no_parameters_checks_nothing(fastapi_client: TestClient, accounts):
    ol, ia = accounts

    response = fastapi_client.get("/account/validate")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"email": None, "username": None}
    ol.get_by_email.assert_not_called()
    ol.get_by_username.assert_not_called()
    ia.get.assert_not_called()


def test_an_available_email_and_username_are_null(fastapi_client: TestClient, accounts, ia_metadata):
    _, sent = ia_metadata

    response = fastapi_client.get("/account/validate", params={"email": "new@example.org", "username": "newuser"})

    assert response.status_code == 200
    assert response.json() == {"email": None, "username": None}
    assert [str(r.url) for r in sent] == ["https://archive.org/metadata/@newuser"]
    assert sent[0].extensions["timeout"]["read"] == 5


def test_a_registered_open_library_email(fastapi_client: TestClient, accounts):
    ol, ia = accounts
    ol.get_by_email.return_value = MagicMock()

    response = fastapi_client.get("/account/validate", params={"email": "old@example.org"})

    assert response.json() == {"email": "Email already registered", "username": None}
    ia.get.assert_not_called()


def test_an_email_with_an_archive_org_account(fastapi_client: TestClient, accounts):
    _, ia = accounts
    ia.get.return_value = MagicMock()

    response = fastapi_client.get("/account/validate", params={"email": "old@example.org"})

    assert response.json() == {"email": "An Internet Archive account already exists with this email", "username": None}
    ia.get.assert_called_once_with(email="old@example.org")


def test_a_username_registered_on_open_library(fastapi_client: TestClient, accounts, ia_metadata):
    ol, _ = accounts
    ol.get_by_username.return_value = MagicMock()
    _, sent = ia_metadata

    response = fastapi_client.get("/account/validate", params={"username": "olduser"})

    assert response.json() == {"email": None, "username": "Username unavailable"}
    assert sent == []


def test_a_username_registered_on_archive_org(fastapi_client: TestClient, accounts, ia_metadata):
    taken, sent = ia_metadata
    taken.add("olduser")

    response = fastapi_client.get("/account/validate", params={"username": "olduser"})

    assert response.json() == {"email": None, "username": "Username unavailable"}
    assert [str(r.url) for r in sent] == ["https://archive.org/metadata/@olduser"]


@pytest.mark.parametrize("username", ["a/b?c", "x/../../details/y", "dots..name", "ab", "a" * 21, "élève", "name\n"])
def test_a_username_signup_would_reject_is_not_looked_up_on_archive_org(fastapi_client: TestClient, accounts, ia_metadata, username):
    ol, _ = accounts
    _, sent = ia_metadata

    response = fastapi_client.get("/account/validate", params={"username": username})

    assert response.json() == {"email": None, "username": None}
    ol.get_by_username.assert_called_once_with(username)
    assert sent == []


def test_a_username_with_every_allowed_character_is_looked_up(fastapi_client: TestClient, accounts, ia_metadata):
    _, sent = ia_metadata

    fastapi_client.get("/account/validate", params={"username": "Ab_9-z"})

    assert [str(r.url) for r in sent] == ["https://archive.org/metadata/@Ab_9-z"]


def _raise(error: Exception):
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise error

    return handler


@pytest.mark.parametrize(
    "handler",
    [
        _raise(httpx2.ConnectError("refused")),
        _raise(httpx2.ReadTimeout("timed out")),
        lambda request: httpx2.Response(502, text="<html>Bad Gateway</html>"),
    ],
    ids=["connection-error", "timeout", "non-json-response"],
)
def test_a_failed_archive_org_check_leaves_the_username_available(fastapi_client: TestClient, accounts, monkeypatch: pytest.MonkeyPatch, handler):
    mock_archive_org(monkeypatch, handler)

    response = fastapi_client.get("/account/validate", params={"username": "someuser"})

    assert response.status_code == 200
    assert response.json() == {"email": None, "username": None}


def test_an_empty_email_is_still_checked(fastapi_client: TestClient, accounts):
    """web.py checked a parameter whenever it was present, even empty."""
    ol, _ = accounts
    ol.get_by_email.return_value = MagicMock()

    response = fastapi_client.get("/account/validate?email=")

    assert response.json() == {"email": "Email already registered", "username": None}
    ol.get_by_email.assert_called_once_with("")


def test_only_the_given_field_is_checked(fastapi_client: TestClient, accounts, ia_metadata):
    _, sent = ia_metadata

    response = fastapi_client.get("/account/validate", params={"email": "new@example.org"})

    assert response.json() == {"email": None, "username": None}
    assert sent == []


def test_the_json_suffix_answers_the_same(fastapi_client: TestClient, accounts):
    """web.py served /account/validate.json as well, by stripping the format suffix."""
    response = fastapi_client.get("/account/validate.json", params={"email": "new@example.org"})

    assert response.status_code == 200
    assert response.json() == {"email": None, "username": None}


def test_a_repeated_parameter_keeps_its_last_value(fastapi_client: TestClient, accounts):
    """web.py's web.input() kept the last repeated value."""
    ol, _ = accounts

    response = fastapi_client.get("/account/validate?email=first@example.org&email=last@example.org")

    assert response.status_code == 200
    ol.get_by_email.assert_called_once_with("last@example.org")
