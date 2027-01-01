from unittest.mock import MagicMock

import httpx2
import pytest

from openlibrary.core import auth


@pytest.fixture
def verify_mocks(monkeypatch):
    get = MagicMock(return_value=MagicMock(json=lambda: {"ok": True}))
    resolve = MagicMock(return_value="10.0.0.1")
    monkeypatch.setattr(auth.httpx2, "get", get)
    monkeypatch.setattr(auth.socket, "gethostbyname", resolve)
    return get, resolve


def test_verify_service_succeeds_for_matching_https_host(verify_mocks):
    get, resolve = verify_mocks
    assert auth.TimedOneTimePassword.verify_service("10.0.0.1", "https://example.org/challenge") is True
    resolve.assert_called_once_with("example.org")
    get.assert_called_once_with("https://example.org/challenge", timeout=5, follow_redirects=True)


@pytest.mark.parametrize(
    ("service_ip", "url", "payload"),
    [
        ("10.0.0.1", "http://example.org/challenge", {"ok": True}),
        ("10.0.0.2", "https://example.org/challenge", {"ok": True}),
        ("10.0.0.1", "https://example.org/challenge", {}),
    ],
)
def test_verify_service_rejects_mismatches(verify_mocks, service_ip, url, payload):
    get, _ = verify_mocks
    get.return_value = MagicMock(json=lambda: payload)
    assert auth.TimedOneTimePassword.verify_service(service_ip, url) is False


def test_verify_service_propagates_timeout(verify_mocks):
    get, _ = verify_mocks
    get.side_effect = httpx2.ReadTimeout("timed out")
    with pytest.raises(httpx2.ReadTimeout):
        auth.TimedOneTimePassword.verify_service("10.0.0.1", "https://example.org/challenge")
