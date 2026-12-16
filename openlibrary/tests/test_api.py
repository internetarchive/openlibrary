from unittest.mock import MagicMock

import pytest

from openlibrary import api


@pytest.fixture
def mock_request(monkeypatch):
    mock = MagicMock()
    monkeypatch.setattr(api.requests, "request", mock)
    return mock


def test_requests_send_default_user_agent(mock_request):
    api.OpenLibrary().get("/works/OL1W")
    assert mock_request.call_args.kwargs["headers"]["User-Agent"] == api.DEFAULT_USER_AGENT


def test_requests_send_given_user_agent_with_other_headers(mock_request):
    ol = api.OpenLibrary(user_agent="MyScript/1.0")
    ol.save("/works/OL1W", {"key": "/works/OL1W"}, comment="test")
    headers = mock_request.call_args.kwargs["headers"]
    assert headers["User-Agent"] == "MyScript/1.0"
    assert headers["Content-Type"] == "application/json"
