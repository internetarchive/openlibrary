from unittest.mock import MagicMock

import httpx2
import pytest

from openlibrary import api


def make_response(status_code=200, **kwargs):
    return httpx2.Response(
        status_code,
        request=httpx2.Request("GET", "https://openlibrary.org"),
        **kwargs,
    )


@pytest.fixture
def mock_request(monkeypatch):
    mock = MagicMock(return_value=make_response(json={}))
    monkeypatch.setattr(api.httpx2, "request", mock)
    return mock


def test_requests_send_default_user_agent(mock_request):
    api.OpenLibrary().get("/works/OL1W")
    assert mock_request.call_args.kwargs["headers"]["User-Agent"] == api.DEFAULT_USER_AGENT
    assert mock_request.call_args.kwargs["follow_redirects"] is True
    assert mock_request.call_args.kwargs["timeout"] is None


def test_requests_send_given_user_agent_with_other_headers(mock_request):
    ol = api.OpenLibrary(user_agent="MyScript/1.0")
    ol.save("/works/OL1W", {"key": "/works/OL1W"}, comment="test")
    headers = mock_request.call_args.kwargs["headers"]
    assert headers["User-Agent"] == "MyScript/1.0"
    assert headers["Content-Type"] == "application/json"


def test_error_response_raises_olerror(mock_request):
    mock_request.return_value = make_response(404, text="not found")

    with pytest.raises(api.OLError) as exc:
        api.OpenLibrary().get("/works/OL1W")
    assert exc.value.code == 404
    assert exc.value.text == "not found"


def test_login_does_not_follow_redirects_and_reads_cookie(mock_request):
    mock_request.return_value = make_response(302, headers={"Set-Cookie": "session=abc; Path=/", "Location": "/"})
    ol = api.OpenLibrary()

    ol.login("joe", "secret")

    assert mock_request.call_args.args == ("POST", "https://openlibrary.org/account/login")
    assert mock_request.call_args.kwargs["params"] == {"username": "joe", "password": "secret"}
    assert mock_request.call_args.kwargs["follow_redirects"] is False
    assert ol.cookie == "session=abc"


@pytest.mark.parametrize("error", [httpx2.ConnectError("refused"), httpx2.ReadTimeout("timed out")])
def test_transport_errors_propagate(mock_request, error):
    mock_request.side_effect = error

    with pytest.raises(type(error)):
        api.OpenLibrary().get("/works/OL1W")


def test_json_decode_error_propagates(mock_request):
    mock_request.return_value = make_response(200, content=b"not json")

    with pytest.raises(ValueError, match="Expecting value"):
        api.OpenLibrary().get("/works/OL1W")
