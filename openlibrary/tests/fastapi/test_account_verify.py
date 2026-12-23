"""`GET /account/verify` on FastAPI: the link in the signup email."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, cast
from unittest.mock import MagicMock
from urllib.parse import unquote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openlibrary.config import LOGIN_COOKIE_NAME
from openlibrary.fastapi import account as fastapi_account
from openlibrary.fastapi.shared.dependencies import get_client_ip

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

URL = "/account/verify"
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
def current_user(monkeypatch: pytest.MonkeyPatch):
    mock = MagicMock(return_value=None)
    monkeypatch.setattr(fastapi_account.accounts, "get_current_user", mock)
    return mock


@pytest.fixture
def verify(monkeypatch: pytest.MonkeyPatch):
    mock = MagicMock(return_value={"s3": {"access": "access", "secret": "secret"}})
    monkeypatch.setattr(fastapi_account.InternetArchiveAccount, "verify", mock)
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


def _set_cookies(response):
    return [value for key, value in response.headers.multi_items() if key.lower() == "set-cookie"]


def _flash_messages(response):
    for header in _set_cookies(response):
        if header.startswith("flash="):
            raw = header.split(";", 1)[0].split("=", 1)[1]
            return json.loads(unquote(raw))
    return []


def test_a_missing_token_redirects_to_signup(fastapi_client: TestClient, verify):
    response = fastapi_client.get(URL, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["Location"] == "/account/create"
    verify.assert_not_called()


def test_a_failed_verification_redirects_to_signup_with_a_flash(fastapi_client: TestClient, verify, current_user):
    verify.return_value = {"error": "invalid_token"}

    response = fastapi_client.get(URL, params={"t": "bad-token"}, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["Location"] == "/account/create"
    assert [(flash["type"], flash["message"]) for flash in _flash_messages(response)] == [
        ("error", "Verification failed. The link may be invalid or expired. Please try registering again.")
    ]


def test_a_failed_verification_for_a_logged_in_patron_goes_to_their_books(fastapi_client: TestClient, verify, current_user):
    verify.return_value = {"error": "invalid_token"}
    current_user.return_value = MagicMock()

    response = fastapi_client.get(URL, params={"t": "bad-token"}, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["Location"] == "/account/books"
    assert _flash_messages(response) == []


def test_a_verified_patron_is_logged_in(fastapi_client: TestClient, verify, audit, monkeypatch: pytest.MonkeyPatch):
    app_metrics = MagicMock()
    monkeypatch.setattr(fastapi_account, "app_metrics", app_metrics)

    response = fastapi_client.get(URL, params={"t": "good-token", "redirect": "/works/OL1W"}, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["Location"] == "/works/OL1W"
    assert verify.call_args.kwargs == {"token": "good-token"}
    assert [(flash["type"], flash["message"]) for flash in _flash_messages(response)] == [("success", "Your email has been verified. You are now logged in.")]
    set_cookies = _set_cookies(response)
    assert any(cookie.startswith(f"{LOGIN_COOKIE_NAME}=") for cookie in set_cookies)
    assert any(cookie.startswith("s3=") for cookie in set_cookies)
    assert any(cookie.startswith("ol_activation=1") and "Max-Age=300" in cookie for cookie in set_cookies)
    app_metrics.email_verification.assert_called_once_with("ok")
    app_metrics.login.assert_called_once_with("email_verification")


def test_the_audit_gets_the_verified_s3_keys(fastapi_client: TestClient, verify, audit):
    fastapi_client.get(URL, params={"t": "good-token"}, follow_redirects=False)

    _, kwargs = audit.call_args
    assert kwargs == {
        "email": None,
        "password": None,
        "require_link": True,
        "s3_access_key": "access",
        "s3_secret_key": "secret",
        "test": False,
    }


def test_pending_action_is_cleared_only_for_a_valid_redirect(fastapi_client: TestClient, verify, audit):
    valid = fastapi_client.get(URL, params={"t": "good-token", "redirect": "/works/OL1W"}, follow_redirects=False)
    fallback = fastapi_client.get(URL, params={"t": "good-token", "redirect": "https://evil.example"}, follow_redirects=False)

    assert any(cookie.startswith("pending_action=") for cookie in _set_cookies(valid))
    assert not any(cookie.startswith("pending_action=") for cookie in _set_cookies(fallback))


def test_a_print_disability_request_is_flashed_and_cleared(fastapi_client: TestClient, verify, audit, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(fastapi_account, "_set_login_cookies_on_response", MagicMock(return_value=MagicMock()))
    fastapi_client.cookies.set("pda", "bard")

    response = fastapi_client.get(URL, params={"t": "good-token"}, follow_redirects=False)
    fastapi_client.cookies.clear()

    assert [(flash["type"], flash["message"].split(".")[0]) for flash in _flash_messages(response)] == [
        ("success", "Your email has been verified"),
        ("info", "Thank you for registering an Open Library account and requesting special print disability access"),
    ]
    assert any(cookie.startswith('pda=""') for cookie in _set_cookies(response))


def test_an_audit_error_returns_to_the_login_form_with_both_messages(fastapi_client: TestClient, verify, audit):
    audit.return_value = {"error": "account_blocked"}

    response = fastapi_client.get(URL, params={"t": "good-token", "redirect": "/works/OL1W"}, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["Location"] == "/account/login?redirect=%2Fworks%2FOL1W&action="
    assert [(flash["type"], flash["message"]) for flash in _flash_messages(response)] == [
        ("success", "Your email has been verified. You are now logged in."),
        ("error", "This account has been blocked"),
    ]
    set_cookies = _set_cookies(response)
    assert any(cookie.startswith("ol_activation=1") for cookie in set_cookies)
    assert not any(cookie.startswith(f"{LOGIN_COOKIE_NAME}=") for cookie in set_cookies)


def test_an_audit_without_a_username_returns_to_the_login_form(fastapi_client: TestClient, verify, audit):
    audit.return_value = {"ia_email": "patron@example.org"}

    response = fastapi_client.get(URL, params={"t": "good-token"}, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["Location"].startswith("/account/login")
    assert "unable to log you in" in _flash_messages(response)[-1]["message"]


@pytest.mark.parametrize(
    ("redirect", "expected"),
    [
        ("/works/OL1W", "/works/OL1W"),
        ("/\\evil.example", "/account/books"),
        ("//evil.example", "/account/books"),
        ("https://evil.example", "/account/books"),
        ("/account/login", "/account/books"),
        ("/account/create", "/account/books"),
        ("/account/verify", "/account/books"),
        ("", "/account/books"),
    ],
)
def test_the_redirect_stays_on_this_site(fastapi_client: TestClient, verify, audit, redirect: str, expected: str):
    response = fastapi_client.get(URL, params={"t": "good-token", "redirect": redirect}, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["Location"] == expected
