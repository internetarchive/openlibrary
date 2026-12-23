"""`/account/login/otp/issue` on FastAPI: the OTP login dialog's send-code step."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from openlibrary.fastapi import account as fastapi_account

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

URL = "/account/login/otp/issue"


@pytest.fixture
def issue_otp(monkeypatch: pytest.MonkeyPatch):
    """The archive.org call, with no network."""
    mock = MagicMock(return_value={"success": True})
    monkeypatch.setattr(fastapi_account, "InternetArchiveAccount", MagicMock(issue_otp=mock))
    return mock


def test_emails_the_submitted_address(fastapi_client: TestClient, issue_otp):
    response = fastapi_client.post(URL, data={"email": "patron@example.org"})

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"success": True}
    assert issue_otp.call_args.args == ("patron@example.org",)


def test_the_forwarded_for_header_is_the_originating_ip(fastapi_client: TestClient, issue_otp):
    """web.py sent the whole X-Forwarded-For value to archive.org."""
    fastapi_client.post(URL, data={"email": "patron@example.org"}, headers={"X-Forwarded-For": "203.0.113.7, 10.0.0.1"})

    assert issue_otp.call_args.kwargs == {"originating_ip": "203.0.113.7, 10.0.0.1"}


def test_the_client_host_is_the_originating_ip_without_a_proxy(fastapi_client: TestClient, issue_otp):
    fastapi_client.post(URL, data={"email": "patron@example.org"})

    assert issue_otp.call_args.kwargs == {"originating_ip": "testclient"}


@pytest.mark.parametrize("data", [{}, {"email": ""}])
def test_a_missing_email_is_refused_without_calling_archive_org(fastapi_client: TestClient, issue_otp, data: dict[str, Any]):
    response = fastapi_client.post(URL, data=data)

    assert response.status_code == 422
    issue_otp.assert_not_called()


def test_rate_limiting_is_a_429(fastapi_client: TestClient, issue_otp):
    issue_otp.return_value = {"error": "too many requests", "code": 429}

    response = fastapi_client.post(URL, data={"email": "patron@example.org"})

    assert response.status_code == 429
    assert response.json() == {"error": "rate_limited"}


def test_another_failure_keeps_its_error_and_status(fastapi_client: TestClient, issue_otp):
    issue_otp.return_value = {"error": "account_not_found", "code": 200}

    response = fastapi_client.post(URL, data={"email": "patron@example.org"})

    assert response.status_code == 200
    assert response.json() == {"error": "account_not_found"}


def test_a_failure_without_a_message_falls_back(fastapi_client: TestClient, issue_otp):
    issue_otp.return_value = {}

    response = fastapi_client.post(URL, data={"email": "patron@example.org"})

    assert response.status_code == 200
    assert response.json() == {"error": "otp_issue_failed"}
