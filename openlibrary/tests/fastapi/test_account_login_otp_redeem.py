"""`POST /account/login/otp/redeem` on FastAPI: the OTP login dialog's code step."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openlibrary.config import LOGIN_COOKIE_NAME
from openlibrary.fastapi import account as fastapi_account
from openlibrary.fastapi.shared.dependencies import get_client_ip

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

URL = "/account/login/otp/redeem"
_CLIENT_IP = "203.0.113.7"


@pytest.fixture(autouse=True)
def _client_ip(fastapi_client: TestClient):
    """The bare test app has no middleware to set req_context, which get_client_ip reads."""
    # TestClient.app is typed as a bare ASGI app.
    cast(FastAPI, fastapi_client.app).dependency_overrides[get_client_ip] = lambda: _CLIENT_IP
    yield
    cast(FastAPI, fastapi_client.app).dependency_overrides.pop(get_client_ip, None)


@pytest.fixture(autouse=True)
def _cookie_dependencies(monkeypatch: pytest.MonkeyPatch):
    """Keep the cookie setup off infobase and the real secret."""
    monkeypatch.setattr(fastapi_account, "generate_login_code_for_user", lambda username: "login-token")
    monkeypatch.setattr(fastapi_account, "encrypt_s3_keys", lambda access, secret: "encrypted-s3")
    monkeypatch.setattr(fastapi_account.OpenLibraryAccount, "get_by_email", lambda email: None)


@pytest.fixture
def redeem(monkeypatch: pytest.MonkeyPatch):
    """archive.org accepts the code and returns S3 keys directly."""
    mock = MagicMock(return_value={"success": True, "values": {"s3": {"access": "access", "secret": "secret"}}})
    monkeypatch.setattr(fastapi_account.InternetArchiveAccount, "redeem_otp", mock)
    return mock


@pytest.fixture
def issue_s3_key(monkeypatch: pytest.MonkeyPatch):
    mock = MagicMock(return_value={"access": "access", "secret": "secret"})
    monkeypatch.setattr(fastapi_account.InternetArchiveAccount, "issue_s3_key", mock)
    return mock


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch):
    mock = MagicMock(
        return_value={
            "ol_username": "testuser",
            "ia_email": "patron@example.org",
            "s3_keys": {"access": "access", "secret": "secret"},
        }
    )
    monkeypatch.setattr(fastapi_account, "audit_accounts", mock)
    return mock


def test_redeems_the_code_and_sets_the_login_cookies(fastapi_client: TestClient, redeem, audit):
    response = fastapi_client.post(URL, data={"email": "patron@example.org", "otp": "123456", "redirect": "/works/OL1W"})

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"success": True, "redirect": "/works/OL1W"}
    assert redeem.call_args.args == ("patron@example.org", "123456")
    assert redeem.call_args.kwargs == {"originating_ip": "testclient"}
    set_cookies = response.headers.get_list("set-cookie")
    assert any(cookie.startswith(f"{LOGIN_COOKIE_NAME}=") for cookie in set_cookies)
    assert any(cookie.startswith("s3=") for cookie in set_cookies)


def test_the_audit_gets_the_redeemed_s3_keys(fastapi_client: TestClient, redeem, audit):
    fastapi_client.post(URL, data={"email": "patron@example.org", "otp": "123456"})

    _, kwargs = audit.call_args
    assert kwargs == {
        "email": None,
        "password": None,
        "require_link": True,
        "s3_access_key": "access",
        "s3_secret_key": "secret",
        "test": False,
    }


def test_the_forwarded_for_header_is_the_originating_ip(fastapi_client: TestClient, redeem, audit):
    """web.py sent the whole X-Forwarded-For value to archive.org."""
    fastapi_client.post(
        URL,
        data={"email": "patron@example.org", "otp": "123456"},
        headers={"X-Forwarded-For": "203.0.113.7, 10.0.0.1"},
    )

    assert redeem.call_args.kwargs == {"originating_ip": "203.0.113.7, 10.0.0.1"}


@pytest.mark.parametrize("data", [{}, {"email": "patron@example.org"}, {"otp": "123456"}, {"email": "", "otp": ""}])
def test_a_missing_email_or_code_is_refused(fastapi_client: TestClient, redeem, audit, data: dict[str, Any]):
    response = fastapi_client.post(URL, data=data)

    assert response.status_code == 422
    redeem.assert_not_called()
    audit.assert_not_called()


def test_a_rejected_code_keeps_its_error(fastapi_client: TestClient, redeem, audit):
    redeem.return_value = {"success": False, "error": "invalid_code"}

    response = fastapi_client.post(URL, data={"email": "patron@example.org", "otp": "123456"})

    assert response.status_code == 200
    assert response.json() == {"error": "invalid_code"}
    audit.assert_not_called()


def test_a_rejected_code_without_a_message_falls_back(fastapi_client: TestClient, redeem, audit):
    redeem.return_value = {"success": False}

    response = fastapi_client.post(URL, data={"email": "patron@example.org", "otp": "123456"})

    assert response.json() == {"error": "invalid_otp"}


def test_s3_keys_are_issued_when_redeem_does_not_return_them(fastapi_client: TestClient, redeem, issue_s3_key, audit):
    redeem.return_value = {"success": True, "values": {"token": "issuer-token"}}

    response = fastapi_client.post(URL, data={"email": "patron@example.org", "otp": "123456"})

    assert response.status_code == 200
    assert response.json()["success"] is True
    assert issue_s3_key.call_args.kwargs == {"email": "patron@example.org", "token": "issuer-token"}


def test_no_s3_keys_at_all_is_an_incomplete_redeem(fastapi_client: TestClient, redeem, issue_s3_key, audit):
    redeem.return_value = {"success": True, "values": {"token": "issuer-token"}}
    issue_s3_key.return_value = None

    response = fastapi_client.post(URL, data={"email": "patron@example.org", "otp": "123456"})

    assert response.status_code == 200
    assert response.json() == {"error": "otp_redeem_incomplete"}
    audit.assert_not_called()


def test_an_audit_error_is_returned(fastapi_client: TestClient, redeem, audit):
    audit.return_value = {"error": "account_blocked"}

    response = fastapi_client.post(URL, data={"email": "patron@example.org", "otp": "123456"})

    assert response.status_code == 200
    assert response.json() == {"error": "account_blocked"}
    assert not any(cookie.startswith(f"{LOGIN_COOKIE_NAME}=") for cookie in response.headers.get_list("set-cookie"))


@pytest.mark.parametrize(
    ("redirect", "expected"),
    [
        ("/works/OL1W", "/works/OL1W"),
        ("/\\evil.example", "/account/books"),
        ("//evil.example", "/account/books"),
        ("https://evil.example", "/account/books"),
        ("/account/login", "/account/books"),
        ("/account/create", "/account/books"),
        ("", "/account/books"),
    ],
)
def test_the_redirect_stays_on_this_site(fastapi_client: TestClient, redeem, audit, redirect: str, expected: str):
    """The OTP component navigates to the returned redirect, so it must not leave the site."""
    response = fastapi_client.post(URL, data={"email": "patron@example.org", "otp": "123456", "redirect": redirect})

    assert response.status_code == 200
    assert response.json() == {"success": True, "redirect": expected}
