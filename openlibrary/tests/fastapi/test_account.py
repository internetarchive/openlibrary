"""Tests for FastAPI account endpoints."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import threading
import time
from contextlib import nullcontext
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import unquote

import httpx2
import pytest
import requests
import web
from fastapi import FastAPI
from fastapi.testclient import TestClient

from infogami import config
from openlibrary.config import LOGIN_COOKIE_NAME
from openlibrary.core.auth import ExpiredTokenError, MissingKeyError
from openlibrary.core.env import get_ol_env
from openlibrary.fastapi.account import _audit_accounts, _audit_accounts_sync
from openlibrary.fastapi.shared.dependencies import get_client_ip
from openlibrary.utils.request_context import RequestContextVars, req_context, site

if TYPE_CHECKING:
    import httpx2
    from fastapi.testclient import TestClient

_DEFAULT_HEADER = "LOW ak:sk"


def _anon_msg(itemname: str | None = "test-item", expires_in: int = 60) -> str:
    """A message as IA signs it: anonymize:<itemname>:<expiry>, or the legacy form with itemname=None."""
    expiry = int(time.time()) + expires_in
    return f"anonymize:{expiry}" if itemname is None else f"anonymize:{itemname}:{expiry}"


_SENTINEL = object()
_CLIENT_IP = "203.0.113.7"


@pytest.fixture(autouse=True)
def _client_ip(fastapi_client: TestClient):
    """The bare test app has no middleware to set req_context, which get_client_ip reads."""
    # TestClient.app is typed as a bare ASGI app.
    cast(FastAPI, fastapi_client.app).dependency_overrides[get_client_ip] = lambda: _CLIENT_IP
    yield
    cast(FastAPI, fastapi_client.app).dependency_overrides.pop(get_client_ip, None)


def _anonymize_post(
    client: TestClient,
    *,
    data: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    hmac_return_value: bool = True,
    hmac_side_effect: Exception | None = None,
    s3auth_result: Any = None,
    get_by_link_result: Any = _SENTINEL,
    anonymize_return_value: Any = None,
    anonymize_side_effect: Any = None,
    real_hmac: bool = False,
    get_by_link_side_effect: Exception | None = None,
) -> tuple[httpx2.Response, Any, MagicMock]:
    if data is None:
        data = {"digest": "d", "msg": _anon_msg()}
    if headers is None:
        headers = {"Authorization": _DEFAULT_HEADER}

    hmac_kw: dict[str, Any] = {}
    if hmac_side_effect is not None:
        hmac_kw["side_effect"] = hmac_side_effect
    else:
        hmac_kw["return_value"] = hmac_return_value

    if s3auth_result is None:
        s3auth_result = {"itemname": "test-item"}

    if get_by_link_result is _SENTINEL:
        mock_account = MagicMock()
        mock_account.username = "testuser"
        mock_account.anonymize = AsyncMock(
            return_value=anonymize_return_value
            or {
                "new_username": "anonymous-abc123",
                "booknotes_count": 0,
                "ratings_count": 0,
                "observations_count": 0,
                "bookshelves_count": 0,
                "merge_request_count": 0,
                "bestbooks_count": 0,
            }
        )
        get_by_link_return = mock_account
    else:
        mock_account = get_by_link_result
        get_by_link_return = get_by_link_result

    if anonymize_side_effect is not None and isinstance(mock_account, MagicMock):
        mock_account.anonymize.side_effect = anonymize_side_effect

    _site_token = site.set(MagicMock())
    _req_token = req_context.set(
        RequestContextVars(
            x_forwarded_for=None,
            user_agent=None,
            lang="en",
            solr_editions=True,
            print_disabled=False,
        )
    )
    try:
        s3auth_kw: dict[str, Any] = {"side_effect": s3auth_result} if isinstance(s3auth_result, Exception) else {"return_value": s3auth_result}
        get_by_link_kw: dict[str, Any] = {"side_effect": get_by_link_side_effect} if get_by_link_side_effect else {"return_value": get_by_link_return}
        with (
            patch("openlibrary.fastapi.account.HMACToken.verify", **hmac_kw) if not real_hmac else nullcontext(),
            patch("openlibrary.fastapi.account.InternetArchiveAccount.s3auth", **s3auth_kw),
            patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_link", **get_by_link_kw) as get_by_link,
            patch("openlibrary.fastapi.account.RunAs"),
            patch("openlibrary.fastapi.account.logger"),
        ):
            response = client.post(
                "/account/anonymize.json",
                data=data,
                headers=headers,
            )
    finally:
        site.reset(_site_token)
        req_context.reset(_req_token)

    return response, mock_account, get_by_link


def test_login_deletes_pending_action_cookie_on_valid_redirect(fastapi_client: TestClient):
    with (
        patch("openlibrary.fastapi.account.audit_accounts") as mock_audit,
        patch("openlibrary.fastapi.account.generate_login_code_for_user") as mock_gen_code,
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email", return_value=None),
    ):
        mock_audit.return_value = {"ol_username": "testuser"}
        mock_gen_code.return_value = "token"

        # Case 1: Valid redirect -> deletes preserve intent cookie
        response = fastapi_client.post(
            "/account/login",
            data={"username": "testuser", "password": "password", "redirect": "/books"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["Location"] == "/books"

        # Check if the set-cookie header deletes "pending_action"
        set_cookies = [val for key, val in response.headers.multi_items() if key.lower() == "set-cookie"]
        assert any("pending_action=" in header for header in set_cookies)

        # Case 2: Invalid/unsafe redirect -> does not delete cookie, redirects to
        # /account/books (same fallback as web.py)
        response = fastapi_client.post(
            "/account/login",
            data={
                "username": "testuser",
                "password": "password",
                "redirect": "http://evil.com",
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["Location"] == "/account/books"

        set_cookies = [val for key, val in response.headers.multi_items() if key.lower() == "set-cookie"]
        assert not any("pending_action=" in header for header in set_cookies)

        # Case 3: Blacklisted redirect -> /account/books
        response = fastapi_client.post(
            "/account/login",
            data={
                "username": "testuser",
                "password": "password",
                "redirect": "/account/login",
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["Location"] == "/account/books"

        # Case 4: Backslash open-redirect (browsers normalize /\host) -> blocked
        response = fastapi_client.post(
            "/account/login",
            data={
                "username": "testuser",
                "password": "password",
                "redirect": "/\\evil.com",
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["Location"] == "/account/books"

        # Case 5: No redirect -> /account/books (web.py default)
        response = fastapi_client.post(
            "/account/login",
            data={"username": "testuser", "password": "password"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["Location"] == "/account/books"


def test_login_with_s3_form_fields_does_not_422(fastapi_client: TestClient):
    """S3-key login via form fields must work without username/password, like web.py."""
    with (
        patch("openlibrary.fastapi.account.audit_accounts") as mock_audit,
        patch("openlibrary.fastapi.account.generate_login_code_for_user") as mock_gen_code,
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email", return_value=None),
    ):
        mock_audit.return_value = {"ol_username": "testuser"}
        mock_gen_code.return_value = "token"

        response = fastapi_client.post(
            "/account/login",
            data={"access": "ak", "secret": "sk"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["Location"] == "/account/books"
        _, kwargs = mock_audit.call_args
        assert kwargs["email"] == ""
        assert kwargs["s3_access_key"] == "ak"
        assert kwargs["s3_secret_key"] == "sk"


def test_login_with_query_string_params(fastapi_client: TestClient):
    """openlibrary/api.py logs in via query string params, like web.py's web.input()."""
    with (
        patch("openlibrary.fastapi.account.audit_accounts") as mock_audit,
        patch("openlibrary.fastapi.account.generate_login_code_for_user") as mock_gen_code,
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email", return_value=None),
    ):
        mock_audit.return_value = {"ol_username": "testuser"}
        mock_gen_code.return_value = "token"

        response = fastapi_client.post(
            "/account/login?username=queryuser&password=querypass&test=true",
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["Location"] == "/account/books"
        _, kwargs = mock_audit.call_args
        assert kwargs["email"] == "queryuser"
        assert kwargs["password"] == "querypass"
        assert kwargs["test"] is True


def test_login_json_with_s3_keys(fastapi_client: TestClient):
    """JSON login with S3 keys mirrors web.py's account_login_json."""
    with (
        patch("openlibrary.fastapi.account.audit_accounts") as mock_audit,
        patch("openlibrary.fastapi.account.generate_login_code_for_user") as mock_gen_code,
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email", return_value=None),
    ):
        mock_audit.return_value = {"ol_username": "testuser"}
        mock_gen_code.return_value = "token"

        response = fastapi_client.post(
            "/account/login",
            json={"access": "ak", "secret": "sk"},
            follow_redirects=False,
        )
        assert response.status_code == 200
        _, kwargs = mock_audit.call_args
        assert kwargs["email"] is None
        assert kwargs["s3_access_key"] == "ak"
        assert kwargs["s3_secret_key"] == "sk"
        set_cookies = [val for key, val in response.headers.multi_items() if key.lower() == "set-cookie"]
        assert any(header.startswith(f"{LOGIN_COOKIE_NAME}=") for header in set_cookies)


def test_login_json_s3_keys_sets_sfw_cookie(fastapi_client: TestClient):
    """JSON S3 login must set the sfw cookie like web.py's account_login_json
    (which looks up the OL account via the audit email)."""
    mock_user = MagicMock()
    mock_user.get_safe_mode.return_value = "yes"
    mock_user.preferences.return_value = {}
    mock_account = MagicMock()
    mock_account.get_user.return_value = mock_user
    with (
        patch("openlibrary.fastapi.account.audit_accounts") as mock_audit,
        patch("openlibrary.fastapi.account.generate_login_code_for_user") as mock_gen_code,
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email", return_value=mock_account) as mock_get_by_email,
    ):
        mock_audit.return_value = {
            "ol_username": "testuser",
            "ia_email": "test@example.com",
        }
        mock_gen_code.return_value = "token"

        response = fastapi_client.post(
            "/account/login",
            json={"access": "ak", "secret": "sk"},
            follow_redirects=False,
        )
        assert response.status_code == 200
        mock_get_by_email.assert_called_once_with("test@example.com")
        set_cookies = [val for key, val in response.headers.multi_items() if key.lower() == "set-cookie"]
        assert any(header.startswith("sfw=yes") for header in set_cookies)


def test_login_deletes_pd_cookie_without_special_access(fastapi_client: TestClient):
    """No special access -> pd cookie is deleted (Max-Age=0), like web.py's expires=1."""
    with (
        patch("openlibrary.fastapi.account.audit_accounts") as mock_audit,
        patch("openlibrary.fastapi.account.generate_login_code_for_user") as mock_gen_code,
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email", return_value=None),
    ):
        mock_audit.return_value = {"ol_username": "testuser"}
        mock_gen_code.return_value = "token"

        response = fastapi_client.post(
            "/account/login",
            data={"username": "testuser", "password": "password", "remember": "true"},
            follow_redirects=False,
        )
        set_cookies = [val for key, val in response.headers.multi_items() if key.lower() == "set-cookie"]
        pd_cookie = next(header for header in set_cookies if header.startswith("pd="))
        assert "Max-Age=0" in pd_cookie


def test_login_sets_pd_cookie_with_special_access(fastapi_client: TestClient):
    """Special access -> pd=1 cookie is set (and persists a year with remember)."""
    with (
        patch("openlibrary.fastapi.account.audit_accounts") as mock_audit,
        patch("openlibrary.fastapi.account.generate_login_code_for_user") as mock_gen_code,
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email", return_value=None),
    ):
        mock_audit.return_value = {"ol_username": "testuser", "special_access": True}
        mock_gen_code.return_value = "token"

        response = fastapi_client.post(
            "/account/login",
            data={"username": "testuser", "password": "password", "remember": "true"},
            follow_redirects=False,
        )
        set_cookies = [val for key, val in response.headers.multi_items() if key.lower() == "set-cookie"]
        pd_cookie = next(header for header in set_cookies if header.startswith("pd=1"))
        assert "Max-Age=31536000" in pd_cookie


def test_login_json_bad_s3_keys_returns_400(fastapi_client: TestClient):
    with (
        patch("openlibrary.fastapi.account.audit_accounts") as mock_audit,
        patch("openlibrary.fastapi.account.generate_login_code_for_user") as mock_gen_code,
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email", return_value=None),
    ):
        mock_audit.return_value = {"error": "invalid_s3keys"}

        response = fastapi_client.post(
            "/account/login",
            json={"access": "bad", "secret": "bad"},
        )
        assert response.status_code == 400
        data = response.json()
        assert data["error"] == "invalid_s3keys"
        assert "errorDisplayString" in data
        mock_gen_code.assert_not_called()


def test_login_json_falls_back_to_infogami_login(fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    """In local dev, JSON username/password falls back to infogami's login, same as web.py."""
    monkeypatch.setattr(get_ol_env(), "LOCAL_DEV", True)
    mock_site_instance = MagicMock()
    mock_site_instance._conn.get_auth_token.return_value = "auth_token"
    seen = {}
    mock_site_instance.login.side_effect = lambda *_: seen.update(ip=web.ctx.ip, pda=web.cookies().get("pda"))
    mock_site = MagicMock()
    mock_site.get.return_value = mock_site_instance

    with patch("openlibrary.fastapi.account.site", mock_site):
        response = fastapi_client.post(
            "/account/login",
            json={"username": "openlibrary", "password": "secret"},
            headers={"Cookie": "pda=session"},
            follow_redirects=False,
        )
    assert response.status_code == 200
    mock_site_instance.login.assert_called_once_with("openlibrary", "secret")
    # Infobase stamps the login transaction with web.ctx.ip and reads its auth cookie from web.cookies().
    assert seen == {"ip": _CLIENT_IP, "pda": "session"}
    set_cookies = [val for key, val in response.headers.multi_items() if key.lower() == "set-cookie"]
    assert any(header.startswith(f"{LOGIN_COOKIE_NAME}=auth_token") for header in set_cookies)


def test_login_json_username_password_refused_outside_local_dev(fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    """Outside local dev, JSON logins without S3 keys never reach infogami's login."""
    monkeypatch.setattr(get_ol_env(), "LOCAL_DEV", False)
    mock_site = MagicMock()

    with patch("openlibrary.fastapi.account.site", mock_site):
        response = fastapi_client.post(
            "/account/login",
            json={"username": "openlibrary", "password": "secret"},
            follow_redirects=False,
        )
    assert response.status_code == 400
    assert response.json()["error"] == "undefined_error"
    mock_site.get.return_value.login.assert_not_called()
    assert not any(c.startswith(f"{LOGIN_COOKIE_NAME}=") for c in response.headers.get_list("set-cookie"))


def test_login_json_route_with_s3_keys(fastapi_client: TestClient):
    """POST /account/login.json logs in with S3 keys, as web.py's account_login_json did."""
    with (
        patch("openlibrary.fastapi.account.audit_accounts") as mock_audit,
        patch("openlibrary.fastapi.account.generate_login_code_for_user") as mock_gen_code,
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email", return_value=None),
    ):
        mock_audit.return_value = {"ol_username": "testuser"}
        mock_gen_code.return_value = "token"

        response = fastapi_client.post(
            "/account/login.json",
            json={"access": "ak", "secret": "sk"},
            follow_redirects=False,
        )
        assert response.status_code == 200
        _, kwargs = mock_audit.call_args
        assert kwargs["email"] is None
        assert kwargs["s3_access_key"] == "ak"
        assert kwargs["s3_secret_key"] == "sk"
        set_cookies = [val for key, val in response.headers.multi_items() if key.lower() == "set-cookie"]
        assert any(header.startswith(f"{LOGIN_COOKIE_NAME}=") for header in set_cookies)


def test_login_missing_username_redirects_to_login_not_422(fastapi_client: TestClient):
    """Missing username/password goes through the audit error path (like web.py),
    not a 422 validation error."""
    with (
        patch("openlibrary.fastapi.account.audit_accounts") as mock_audit,
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email", return_value=None),
    ):
        mock_audit.return_value = {"error": "missing_fields"}

        response = fastapi_client.post(
            "/account/login",
            data={"password": "secret"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["Location"].startswith("/account/login")
        _, kwargs = mock_audit.call_args
        assert kwargs["email"] == ""


def test_login_sets_s3_cookie_when_s3_keys_present(fastapi_client: TestClient):
    with (
        patch("openlibrary.fastapi.account.audit_accounts") as mock_audit,
        patch("openlibrary.fastapi.account.generate_login_code_for_user") as mock_gen_code,
        patch("openlibrary.fastapi.account.encrypt_s3_keys", return_value="encrypted_token") as mock_encrypt,
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email", return_value=None),
    ):
        mock_audit.return_value = {
            "ol_username": "testuser",
            "s3_keys": {"access": "test_access", "secret": "test_secret"},
        }
        mock_gen_code.return_value = "token"

        response = fastapi_client.post(
            "/account/login",
            data={"username": "testuser", "password": "password"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        mock_encrypt.assert_called_once_with("test_access", "test_secret")
        set_cookies = [val for key, val in response.headers.multi_items() if key.lower() == "set-cookie"]
        assert any("s3=" in header for header in set_cookies)


def test_logout_deletes_s3_cookie(fastapi_client: TestClient):
    response = fastapi_client.post("/account/logout", follow_redirects=False)
    assert response.status_code == 303
    set_cookies = [val for key, val in response.headers.multi_items() if key.lower() == "set-cookie"]
    assert any('s3=""' in header or "s3=;" in header for header in set_cookies)


def test_logout_clears_vf(fastapi_client: TestClient):
    """vf is checked ahead of the session cookie and must be shed on logout (host-only)."""
    response = fastapi_client.post("/account/logout", follow_redirects=False)
    assert response.status_code == 303
    set_cookies = [val for key, val in response.headers.multi_items() if key.lower() == "set-cookie"]
    cleared = [h for h in set_cookies if h.startswith(('vf=""', "vf=;"))]
    assert cleared, "vf not cleared on logout"
    assert "domain=" not in cleared[0].lower()


def test_logout_redirects_to_referer(fastapi_client: TestClient):
    # Same-origin referer (browser sends the full URL) -> back to that path
    response = fastapi_client.post(
        "/account/logout",
        headers={"Referer": "http://testserver/books/OL1M"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["Location"] == "/books/OL1M"

    # Offsite referer -> home, not offsite (legacy web.py redirects raw referer)
    response = fastapi_client.post(
        "/account/logout",
        headers={"Referer": "http://evil.com/phish"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["Location"] == "/"

    # No referer -> home
    response = fastapi_client.post("/account/logout", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["Location"] == "/"


def test_login_error_redirects_to_login_with_flash(fastapi_client: TestClient):
    with (
        patch("openlibrary.fastapi.account.audit_accounts") as mock_audit,
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email") as mock_get_by_email,
    ):
        mock_audit.return_value = {"error": "account_bad_password"}

        response = fastapi_client.post(
            "/account/login",
            data={"username": "testuser", "password": "wrong", "redirect": "/books"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        location = response.headers["Location"]
        assert location.startswith("/account/login")
        assert "redirect=%2Fbooks" in location
        assert "username=testuser" in location
        mock_get_by_email.assert_not_called()

        set_cookies = [val for key, val in response.headers.multi_items() if key.lower() == "set-cookie"]
        flash = [unquote(header) for header in set_cookies if "flash=" in header]
        assert flash
        assert "Wrong password" in flash[0]


def test_login_without_username_redirects_to_login(fastapi_client: TestClient):
    with (
        patch("openlibrary.fastapi.account.audit_accounts") as mock_audit,
        patch("openlibrary.fastapi.account.generate_login_code_for_user") as mock_gen_code,
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email", return_value=None),
    ):
        mock_audit.return_value = {}
        mock_gen_code.return_value = "token"

        response = fastapi_client.post(
            "/account/login",
            data={"username": "testuser", "password": "password"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["Location"].startswith("/account/login")
        mock_gen_code.assert_not_called()


def test_login_sets_sfw_and_banner_cookies(fastapi_client: TestClient):
    mock_user = MagicMock()
    mock_user.get_safe_mode.return_value = "yes"
    mock_user.preferences.return_value = {"yrg_banner_pref": "yrg_banner"}
    mock_account = MagicMock()
    mock_account.get_user.return_value = mock_user
    with (
        patch("openlibrary.fastapi.account.audit_accounts") as mock_audit,
        patch("openlibrary.fastapi.account.generate_login_code_for_user") as mock_gen_code,
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email", return_value=mock_account) as mock_get_by_email,
    ):
        mock_audit.return_value = {"ol_username": "testuser", "ia_email": "test@example.com"}
        mock_gen_code.return_value = "token"

        response = fastapi_client.post(
            "/account/login",
            data={"username": "testuser", "password": "password"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        mock_get_by_email.assert_called_once_with("testuser")
        set_cookies = [val for key, val in response.headers.multi_items() if key.lower() == "set-cookie"]
        assert any(header.startswith("sfw=yes") for header in set_cookies)
        assert any(header.startswith("yrg_banner=1") for header in set_cookies)


def test_login_follow_action_subscribes_and_flashes(fastapi_client: TestClient):
    mock_account = MagicMock()
    mock_account.username = "testuser"
    mock_account.get_user.return_value = None
    with (
        patch("openlibrary.fastapi.account.audit_accounts") as mock_audit,
        patch("openlibrary.fastapi.account.generate_login_code_for_user") as mock_gen_code,
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email", return_value=mock_account),
        patch(
            "openlibrary.fastapi.account.OpenLibraryAccount.get_by_username",
            return_value={"data": {"displayname": "Some Publisher"}},
        ),
        patch("openlibrary.fastapi.account.PubSub.subscribe", new_callable=AsyncMock) as mock_subscribe,
    ):
        mock_audit.return_value = {"ol_username": "testuser"}
        mock_gen_code.return_value = "token"

        response = fastapi_client.post(
            "/account/login",
            data={"username": "testuser", "password": "password", "action": "follow:publisher"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        mock_subscribe.assert_called_once_with(subscriber="testuser", publisher="publisher")
        set_cookies = [val for key, val in response.headers.multi_items() if key.lower() == "set-cookie"]
        flash = [unquote(header) for header in set_cookies if "flash=" in header]
        assert flash
        assert "following" in flash[0]


def test_login_forwards_s3_headers_to_audit(fastapi_client: TestClient):
    with (
        patch("openlibrary.fastapi.account.audit_accounts") as mock_audit,
        patch("openlibrary.fastapi.account.generate_login_code_for_user") as mock_gen_code,
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email", return_value=None),
    ):
        mock_audit.return_value = {"ol_username": "testuser"}
        mock_gen_code.return_value = "token"

        response = fastapi_client.post(
            "/account/login",
            data={"username": "", "password": ""},
            headers={"X-S3-Access": "ak", "X-S3-Secret": "sk"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        _, kwargs = mock_audit.call_args
        assert kwargs["email"] == ""
        assert kwargs["s3_access_key"] == "ak"
        assert kwargs["s3_secret_key"] == "sk"


def _record_ctx_ip(result):
    """An audit_accounts stand-in that records web.ctx.ip, which Infobase stamps on the transactions it writes,
    and whether it ran on the event loop, which its blocking calls would stall."""
    seen = {}

    def fake_audit(**kwargs):
        seen["ip"] = web.ctx.get("ip")
        try:
            asyncio.get_running_loop()
            seen["on_event_loop"] = True
        except RuntimeError:
            seen["on_event_loop"] = False
        return result

    return fake_audit, seen


def test_login_sets_client_ip_for_infobase_writes(fastapi_client: TestClient):
    """audit_accounts can create or activate the OL account; an empty ip made Postgres reject the transaction row."""
    fake_audit, seen = _record_ctx_ip({"ol_username": "testuser"})
    with (
        patch("openlibrary.fastapi.account.audit_accounts", side_effect=fake_audit),
        patch("openlibrary.fastapi.account.generate_login_code_for_user", return_value="token"),
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email", return_value=None),
    ):
        response = fastapi_client.post(
            "/account/login",
            data={"username": "testuser", "password": "password"},
            follow_redirects=False,
        )
    assert response.status_code == 303
    assert seen["ip"] == _CLIENT_IP
    assert seen["on_event_loop"] is False


def test_login_json_sets_client_ip_for_infobase_writes(fastapi_client: TestClient):
    fake_audit, seen = _record_ctx_ip({"ol_username": "testuser"})
    with (
        patch("openlibrary.fastapi.account.audit_accounts", side_effect=fake_audit),
        patch("openlibrary.fastapi.account.generate_login_code_for_user", return_value="token"),
        patch("openlibrary.fastapi.account.OpenLibraryAccount.get_by_email", return_value=None),
    ):
        response = fastapi_client.post("/account/login", json={"access": "ak", "secret": "sk"})
    assert response.status_code == 200
    assert seen["ip"] == _CLIENT_IP
    assert seen["on_event_loop"] is False


def _record_pda_cookie(seen):
    def fake_audit(**kwargs):
        seen.append(web.cookies().get("pda"))
        return {"ol_username": "testuser"}

    return fake_audit


def test_login_passes_the_pda_cookie_to_audit_accounts(fastapi_client: TestClient):
    """audit_accounts records a print-disability request from the "pda" cookie; web.py login then flashes and clears it."""
    seen = []
    with (
        patch("openlibrary.fastapi.account.audit_accounts", side_effect=_record_pda_cookie(seen)),
        patch("openlibrary.fastapi.account._set_login_cookies_on_response", return_value=MagicMock()),
    ):
        fastapi_client.cookies.set("pda", "bard")
        response = fastapi_client.post("/account/login", data={"username": "testuser", "password": "password"}, follow_redirects=False)
        fastapi_client.cookies.clear()
        second = fastapi_client.post("/account/login", data={"username": "testuser", "password": "password"}, follow_redirects=False)
    assert seen == ["bard", None]
    set_cookies = response.headers.get_list("set-cookie")
    assert any(c.startswith("flash=") and "print%20disability" in c for c in set_cookies)
    assert any(c.startswith('pda=""') for c in set_cookies)
    assert not any(c.startswith(("flash=", "pda=")) for c in second.headers.get_list("set-cookie"))


def test_audit_accounts_does_not_see_a_previous_requests_cookies_on_the_same_thread():
    """Threadpool threads are reused, and web.cookies() caches per thread."""
    seen = []
    with patch("openlibrary.fastapi.account.audit_accounts", side_effect=_record_pda_cookie(seen)):
        _audit_accounts_sync(_CLIENT_IP, "pda=bard")
        _audit_accounts_sync(_CLIENT_IP, "")
    assert seen == ["bard", None]


def test_logins_of_one_patron_run_one_at_a_time():
    """Concurrent first logins would both create the patron's OL account."""
    running = []

    def fake_audit(**kwargs):
        running.append(kwargs["email"])
        threading.Event().wait(0.05)
        assert running == [kwargs["email"]]
        running.remove(kwargs["email"])
        return {}

    async def two_logins():
        request = MagicMock(headers={})
        await asyncio.gather(*(_audit_accounts(request, _CLIENT_IP, email=email, s3_access_key=None) for email in ("Racer@example.com", "racer@example.com")))

    with patch("openlibrary.fastapi.account.audit_accounts", side_effect=fake_audit):
        asyncio.run(two_logins())


class TestAnonymizeAccount:
    def test_success(self, fastapi_client: TestClient):
        resp, mock_account, _ = _anonymize_post(fastapi_client)

        assert resp.status_code == 200
        data = resp.json()
        assert data["new_username"] == "anonymous-abc123"
        mock_account.anonymize.assert_awaited_once_with(_CLIENT_IP, test=False)

    def test_success_with_test_mode(self, fastapi_client: TestClient):
        resp, mock_account, _ = _anonymize_post(
            fastapi_client,
            data={"test": "true", "digest": "d", "msg": _anon_msg()},
        )

        assert resp.status_code == 200
        mock_account.anonymize.assert_awaited_once_with(_CLIENT_IP, test=True)

    def test_hmac_failure(self, fastapi_client: TestClient):
        resp, _, _get_by_link = _anonymize_post(fastapi_client, hmac_return_value=False)

        assert resp.status_code == 401
        assert resp.json()["detail"] == "Unauthorized"

    def test_expired_token(self, fastapi_client: TestClient):
        resp, _, _get_by_link = _anonymize_post(fastapi_client, hmac_side_effect=ExpiredTokenError())

        assert resp.status_code == 401
        assert resp.json()["detail"] == "Unauthorized"

    def test_missing_key(self, fastapi_client: TestClient):
        resp, _, _get_by_link = _anonymize_post(fastapi_client, hmac_side_effect=MissingKeyError())

        assert resp.status_code == 503
        assert resp.json()["detail"] == "Service Unavailable"

    def test_bad_hmac_format(self, fastapi_client: TestClient):
        resp, _, _get_by_link = _anonymize_post(fastapi_client, hmac_side_effect=ValueError())

        assert resp.status_code == 400
        assert resp.json()["detail"] == "Bad Request"

    def test_malformed_auth_header(self, fastapi_client: TestClient):
        resp, _, _get_by_link = _anonymize_post(fastapi_client, headers={"Authorization": "BAD bad_format"})

        assert resp.status_code == 400
        assert resp.json()["detail"] == "Malformed Authorization Header"

    def test_missing_auth_header(self, fastapi_client: TestClient):
        resp, _, _get_by_link = _anonymize_post(fastapi_client, headers={})

        assert resp.status_code == 400
        assert resp.json()["detail"] == "Malformed Authorization Header"

    @pytest.mark.parametrize("code", [401, 403])
    def test_s3_auth_rejected(self, fastapi_client: TestClient, code: int):
        resp, mock_account, _ = _anonymize_post(fastapi_client, s3auth_result={"error": "bad keys", "code": code})

        assert resp.status_code == 401
        mock_account.anonymize.assert_not_awaited()

    @pytest.mark.parametrize(
        "s3auth_result",
        [
            {"error": "down", "code": 503},
            {"error": "rate limited", "code": 429},
            {"error": "wrong url", "code": 404},
            {"error": "not json", "code": 200},
            {"error": "no code"},
            requests.ConnectionError("refused"),
            requests.Timeout("timed out"),
        ],
    )
    def test_s3_auth_unavailable(self, fastapi_client: TestClient, s3auth_result):
        resp, mock_account, _ = _anonymize_post(fastapi_client, s3auth_result=s3auth_result)

        # The keys weren't checked. Not a 404, so IA never mistakes this for "no linked account"
        assert resp.status_code == 502
        mock_account.anonymize.assert_not_awaited()

    def test_account_not_found(self, fastapi_client: TestClient):
        resp, _, _get_by_link = _anonymize_post(fastapi_client, get_by_link_result=None)

        assert resp.status_code == 404
        assert resp.json()["detail"] == "no_linked_account"

    def test_looks_up_the_s3_keys_account(self, fastapi_client: TestClient):
        resp, _, get_by_link = _anonymize_post(fastapi_client)

        assert resp.status_code == 200
        get_by_link.assert_called_once_with("test-item")

    def test_lookup_failure_is_not_no_linked_account(self, fastapi_client: TestClient):
        resp, _, _get_by_link = _anonymize_post(fastapi_client, get_by_link_side_effect=RuntimeError("store down"))

        assert resp.status_code == 500

    def test_signed_itemname_must_match_s3_keys(self, fastapi_client: TestClient):
        resp, mock_account, get_by_link = _anonymize_post(fastapi_client, data={"digest": "d", "msg": _anon_msg("someone-else")})

        assert resp.status_code == 401
        mock_account.anonymize.assert_not_awaited()
        get_by_link.assert_not_called()

    @pytest.mark.parametrize("itemname", ["test-item", None])
    def test_s3auth_without_itemname(self, fastapi_client: TestClient, itemname: str | None):
        resp, _, get_by_link = _anonymize_post(
            fastapi_client,
            data={"digest": "d", "msg": _anon_msg(itemname)},
            s3auth_result={"username": "x"},
        )

        assert resp.status_code == 401
        get_by_link.assert_not_called()

    def test_legacy_msg_without_itemname(self, fastapi_client: TestClient):
        # Accepted until IA deploys the bound form; the S3 keys alone pick the account
        resp, mock_account, _ = _anonymize_post(fastapi_client, data={"digest": "d", "msg": _anon_msg(None)})

        assert resp.status_code == 200
        mock_account.anonymize.assert_awaited_once_with(_CLIENT_IP, test=False)

    @pytest.mark.parametrize(
        "msg",
        [
            "m",
            "",
            "link:test-item:9999999999",
            "anonymize::9999999999",
            "anonymize:a:b:9999999999",
            "anonymize:test-item:inf",
            "anonymize:test-item:nan",
            "anonymize:nan",
            # further out than IA ever signs
            pytest.param(_anon_msg(expires_in=24 * 60 * 60), id="expiry_a_day_out"),
        ],
    )
    def test_not_an_anonymize_msg(self, fastapi_client: TestClient, msg):
        resp, mock_account, _ = _anonymize_post(fastapi_client, data={"digest": "d", "msg": msg})

        assert resp.status_code == 400
        mock_account.anonymize.assert_not_awaited()

    @pytest.mark.parametrize(("sign_with", "ex_status"), [("test-secret", 200), ("wrong-secret", 401)])
    def test_real_hmac(self, fastapi_client: TestClient, monkeypatch: pytest.MonkeyPatch, sign_with: str, ex_status: int):
        # HMACToken.verify unmocked, over the bound message as petabox signs it
        monkeypatch.setattr(config, "ia_sync_secret", "test-secret", raising=False)
        msg = _anon_msg()
        digest = hmac.new(sign_with.encode(), msg.encode(), hashlib.sha256).hexdigest()

        resp, _, _get_by_link = _anonymize_post(fastapi_client, data={"digest": digest, "msg": msg}, real_hmac=True)

        assert resp.status_code == ex_status

    def test_internal_error(self, fastapi_client: TestClient):
        mock_account = MagicMock()
        mock_account.username = "testuser"
        mock_account.anonymize = AsyncMock(side_effect=RuntimeError("something went wrong"))

        resp, _, _get_by_link = _anonymize_post(fastapi_client, get_by_link_result=mock_account)

        assert resp.status_code == 500
        assert resp.json()["detail"] == "Internal Server Error"
