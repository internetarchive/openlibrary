"""`POST /account/audit` on FastAPI: the `audit_accounts` result for an email and password."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock, patch

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openlibrary.fastapi.shared.dependencies import get_client_ip

if TYPE_CHECKING:
    import httpx2
    from fastapi.testclient import TestClient

_CLIENT_IP = "203.0.113.7"


@pytest.fixture(autouse=True)
def _client_ip(fastapi_client: TestClient):
    """The bare test app has no middleware to set req_context, which get_client_ip reads."""
    # TestClient.app is typed as a bare ASGI app.
    cast(FastAPI, fastapi_client.app).dependency_overrides[get_client_ip] = lambda: _CLIENT_IP
    yield
    cast(FastAPI, fastapi_client.app).dependency_overrides.pop(get_client_ip, None)


def _post_audit(client: TestClient, **kwargs: Any) -> tuple[httpx2.Response, dict[str, Any], MagicMock]:
    result = {
        "authenticated": True,
        "ia_email": "test@example.com",
        "ol_username": "testuser",
        "s3_keys": {"access": "ak", "secret": "sk"},
    }
    with patch("openlibrary.fastapi.account.audit_accounts", return_value=result) as mock_audit:
        response = client.post("/account/audit", **kwargs)
    return response, result, mock_audit


def test_audit_returns_the_audit_accounts_result(fastapi_client: TestClient):
    response, result, mock_audit = _post_audit(
        fastapi_client,
        data={"email": "test@example.com", "password": "secret"},
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == result
    _, kwargs = mock_audit.call_args
    assert kwargs == {"email": "test@example.com", "password": "secret", "s3_access_key": None, "s3_secret_key": None, "test": False}


def test_audit_reads_the_query_string_as_web_input_did(fastapi_client: TestClient):
    """web.py's web.input() merged the query string into the form fields."""
    response, _, mock_audit = _post_audit(
        fastapi_client,
        params={"email": "query@example.com", "password": "querypass", "test": "True"},
    )

    assert response.status_code == 200
    _, kwargs = mock_audit.call_args
    assert kwargs == {"email": "query@example.com", "password": "querypass", "s3_access_key": None, "s3_secret_key": None, "test": True}


def test_audit_form_fields_win_over_the_query_string(fastapi_client: TestClient):
    _, _, mock_audit = _post_audit(
        fastapi_client,
        params={"email": "query@example.com", "password": "querypass"},
        data={"email": "form@example.com", "password": "formpass", "test": "false"},
    )

    _, kwargs = mock_audit.call_args
    assert kwargs == {"email": "form@example.com", "password": "formpass", "s3_access_key": None, "s3_secret_key": None, "test": False}


def test_audit_defaults_to_an_empty_email_and_password(fastapi_client: TestClient):
    response, _, mock_audit = _post_audit(fastapi_client)

    assert response.status_code == 200
    _, kwargs = mock_audit.call_args
    assert kwargs == {"email": "", "password": "", "s3_access_key": None, "s3_secret_key": None, "test": False}


@pytest.mark.parametrize("test_value", ["true", "TRUE", "True"])
def test_audit_only_enables_test_mode_for_true(fastapi_client: TestClient, test_value: str):
    _, _, mock_audit = _post_audit(fastapi_client, data={"test": test_value})

    _, kwargs = mock_audit.call_args
    assert kwargs["test"] is True
