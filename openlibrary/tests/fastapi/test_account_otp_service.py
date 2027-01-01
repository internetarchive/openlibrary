"""`/account/otp/issue` and `/account/otp/redeem`: the OTP service lending nodes call."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import httpx2
import pytest

from openlibrary.fastapi import account as fastapi_account

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

ISSUE_URL = "/account/otp/issue"
REDEEM_URL = "/account/otp/redeem"
AUTH = {"Authorization": "LOW access:secret"}
SERVICE_IP = "203.0.113.7"


@pytest.fixture(autouse=True)
def otp_service_enabled(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(fastapi_account, "OTP_SERVICE_ENABLED", True)


@pytest.fixture
def s3auth(monkeypatch: pytest.MonkeyPatch):
    mock = MagicMock(return_value={"success": True, "itemname": "@testuser"})
    monkeypatch.setattr(fastapi_account.InternetArchiveAccount, "s3auth", mock)
    return mock


@pytest.fixture
def otp(monkeypatch: pytest.MonkeyPatch):
    mock = MagicMock()
    mock.is_ratelimited.return_value = None
    mock.generate.return_value = "abc123"
    mock.verify_service.return_value = True
    monkeypatch.setattr(fastapi_account, "OTP", mock)
    return mock


@pytest.fixture
def sendmail(monkeypatch: pytest.MonkeyPatch):
    mock = MagicMock()
    monkeypatch.setattr(fastapi_account.web, "sendmail", mock)
    monkeypatch.setattr(fastapi_account.config, "from_address", "Open Library <noreply@example.org>", raising=False)
    return mock


def _headers(**extra):
    return {**AUTH, "X-Forwarded-For": SERVICE_IP, **extra}


@pytest.mark.parametrize("url", [ISSUE_URL, REDEEM_URL])
def test_a_disabled_service_is_503_without_checking_keys(fastapi_client: TestClient, s3auth, monkeypatch: pytest.MonkeyPatch, url):
    monkeypatch.setattr(fastapi_account, "OTP_SERVICE_ENABLED", False)

    response = fastapi_client.post(url, data={"email": "test@example.com", "ip": "1.2.3.4"}, headers=_headers())

    assert response.status_code == 503
    assert response.json() == {"error": "otp_service_disabled"}
    s3auth.assert_not_called()


@pytest.mark.parametrize(
    ("url", "headers"),
    [
        (ISSUE_URL, {}),
        (ISSUE_URL, {"Authorization": "Bearer token"}),
        (ISSUE_URL, {"Authorization": "LOW access:"}),
        (REDEEM_URL, {}),
        (REDEEM_URL, {"Authorization": "LOW accessonly"}),
    ],
)
def test_a_bad_authorization_header_is_401(fastapi_client: TestClient, s3auth, url, headers: dict[str, Any]):
    response = fastapi_client.post(url, data={"email": "test@example.com", "ip": "1.2.3.4"}, headers=headers)

    assert response.status_code == 401
    assert response.json() == {"error": "missing_or_invalid_authorization"}
    s3auth.assert_not_called()


def test_rejected_keys_are_401(fastapi_client: TestClient, s3auth):
    s3auth.return_value = {"error": "invalid_s3keys", "code": 401}

    response = fastapi_client.post(ISSUE_URL, data={"email": "test@example.com", "ip": "1.2.3.4"}, headers=_headers())

    assert response.status_code == 401
    assert response.json() == {"error": "unauthorized"}


def test_an_auth_service_outage_is_503(fastapi_client: TestClient, s3auth):
    """A 5xx from xauthn is our problem, not the caller's."""
    s3auth.return_value = {"error": "service error", "code": 503}

    response = fastapi_client.post(ISSUE_URL, data={"email": "test@example.com", "ip": "1.2.3.4"}, headers=_headers())

    assert response.status_code == 503
    assert response.json() == {"error": "auth_service_unavailable"}


@pytest.mark.parametrize("error", [httpx2.ReadTimeout("timed out"), httpx2.ConnectError("refused")])
def test_an_unreachable_auth_service_is_503(fastapi_client: TestClient, s3auth, error):
    s3auth.side_effect = error

    response = fastapi_client.post(ISSUE_URL, data={"email": "test@example.com", "ip": "1.2.3.4"}, headers=_headers())

    assert response.status_code == 503
    assert response.json() == {"error": "auth_service_unavailable"}


def test_the_s3_keys_are_stripped(fastapi_client: TestClient, s3auth, otp, sendmail):
    fastapi_client.post(
        ISSUE_URL,
        data={"email": "test@example.com", "ip": "1.2.3.4"},
        headers=_headers(Authorization="LOW  access : sec:ret "),
    )

    s3auth.assert_called_once_with("access", "sec:ret")


def test_issue_sends_the_code_by_default(fastapi_client: TestClient, s3auth, otp, sendmail):
    response = fastapi_client.post(ISSUE_URL, data={"email": "test@example.com", "ip": "1.2.3.4"}, headers=_headers())

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"success": "issued"}
    otp.generate.assert_called_once_with(SERVICE_IP, "test@example.com", "1.2.3.4")
    sendmail.assert_called_once_with(
        "Open Library <noreply@example.org>",
        "test@example.com",
        subject="Your One Time Password",
        message="Your one time password is: ABC123",
    )


def test_issue_can_skip_the_email(fastapi_client: TestClient, s3auth, otp, sendmail):
    response = fastapi_client.post(
        ISSUE_URL,
        data={"email": "test@example.com", "ip": "1.2.3.4", "sendmail": "false"},
        headers=_headers(),
    )

    assert response.status_code == 200
    sendmail.assert_not_called()


def test_issue_normalizes_a_plus_address(fastapi_client: TestClient, s3auth, otp, sendmail):
    fastapi_client.post(ISSUE_URL, data={"email": "Test User@Example.com", "ip": "1.2.3.4"}, headers=_headers())

    otp.generate.assert_called_once_with(SERVICE_IP, "test+user@example.com", "1.2.3.4")


def test_issue_missing_keys_lists_them_in_order(fastapi_client: TestClient, s3auth, otp):
    response = fastapi_client.post(ISSUE_URL, headers={**AUTH})

    assert response.status_code == 400
    assert response.json() == {"error": "missing_keys", "missing_keys": ["email", "ip", "service_ip"]}


def test_issue_missing_service_ip_is_400(fastapi_client: TestClient, s3auth, otp):
    """No X-Forwarded-For means no service_ip, as when a caller bypasses nginx."""
    response = fastapi_client.post(ISSUE_URL, data={"email": "test@example.com", "ip": "1.2.3.4"}, headers=AUTH)

    assert response.status_code == 400
    assert response.json() == {"error": "missing_keys", "missing_keys": ["service_ip"]}


def test_a_failed_challenge_is_403(fastapi_client: TestClient, s3auth, otp):
    otp.verify_service.return_value = False

    response = fastapi_client.post(
        ISSUE_URL,
        data={"email": "test@example.com", "ip": "1.2.3.4", "challenge_url": "https://example.org/challenge"},
        headers=_headers(),
    )

    assert response.status_code == 403
    assert response.json() == {"error": "challenge_failed"}
    otp.generate.assert_not_called()


def test_a_ratelimit_is_429_and_keeps_its_body(fastapi_client: TestClient, s3auth, otp):
    limit = {"ttl": 60, "key": "otp-client:203.0.113.7:email:test@example.com"}
    otp.is_ratelimited.return_value = {"error": "ratelimit", "ratelimit": limit}

    response = fastapi_client.post(ISSUE_URL, data={"email": "test@example.com", "ip": "1.2.3.4"}, headers=_headers())

    assert response.status_code == 429
    assert response.json() == {"error": "ratelimit", "ratelimit": limit}


def test_issue_reads_the_query_string_as_web_input_did(fastapi_client: TestClient, s3auth, otp, sendmail):
    response = fastapi_client.post(ISSUE_URL, params={"email": "test@example.com", "ip": "1.2.3.4"}, headers=_headers())

    assert response.status_code == 200
    assert response.json() == {"success": "issued"}


def test_redeem_accepts_a_valid_code(fastapi_client: TestClient, s3auth, otp):
    otp.is_valid.return_value = True

    response = fastapi_client.post(
        REDEEM_URL,
        data={"email": "test@example.com", "ip": "1.2.3.4", "otp": "abc123"},
        headers=_headers(),
    )

    assert response.status_code == 200
    assert response.json() == {"success": "redeemed"}
    otp.is_valid.assert_called_once_with("test@example.com", "1.2.3.4", SERVICE_IP, "abc123")


def test_a_mismatched_code_is_401_and_logs_without_the_full_email(fastapi_client: TestClient, s3auth, otp, caplog):
    otp.is_valid.return_value = False

    with caplog.at_level(logging.WARNING, logger="openlibrary.fastapi.account"):
        response = fastapi_client.post(
            REDEEM_URL,
            data={"email": "test@example.com", "ip": "1.2.3.4", "otp": "wrong"},
            headers=_headers(),
        )

    assert response.status_code == 401
    assert response.json() == {"error": "otp_mismatch"}
    assert SERVICE_IP in caplog.text
    assert "otp_mismatch" in caplog.text
    assert "redeem" in caplog.text
    assert "test@example.com" not in caplog.text


def test_redeem_missing_keys_lists_them_in_order(fastapi_client: TestClient, s3auth, otp):
    response = fastapi_client.post(REDEEM_URL, data={"email": "test@example.com"}, headers=AUTH)

    assert response.status_code == 400
    assert response.json() == {"error": "missing_keys", "missing_keys": ["ip", "service_ip", "otp"]}


def test_redeem_normalizes_a_plus_address(fastapi_client: TestClient, s3auth, otp):
    otp.is_valid.return_value = True

    fastapi_client.post(
        REDEEM_URL,
        data={"email": "Test User@Example.com", "ip": "1.2.3.4", "otp": "abc123"},
        headers=_headers(),
    )

    otp.is_valid.assert_called_once_with("test+user@example.com", "1.2.3.4", SERVICE_IP, "abc123")


def test_the_success_log_names_the_service_ip(fastapi_client: TestClient, s3auth, otp, sendmail, caplog):
    with caplog.at_level(logging.INFO, logger="openlibrary.fastapi.account"):
        fastapi_client.post(ISSUE_URL, data={"email": "test@example.com", "ip": "1.2.3.4"}, headers=_headers())

    assert SERVICE_IP in caplog.text
    assert "otp issue ok" in caplog.text
    assert "test@example.com" not in caplog.text


@pytest.mark.parametrize(
    ("email", "expected"),
    [
        ("alice@example.org", "al***@example.org"),
        ("a@b.c", "a***@b.c"),
        ("", "***"),
        ("notanemail", "***"),
    ],
)
def test_mask_email(email: str, expected: str):
    assert fastapi_account._mask_email(email) == expected


def test_every_error_code_has_a_status():
    """A code with no mapping silently degrades to 400. Keep them in step."""
    emitted = {
        "otp_service_disabled",
        "missing_or_invalid_authorization",
        "unauthorized",
        "auth_service_unavailable",
        "missing_keys",
        "challenge_failed",
        "ratelimit",
        "otp_mismatch",
    }
    assert emitted <= set(fastapi_account.OTP_ERROR_STATUS)
