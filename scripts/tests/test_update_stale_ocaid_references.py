import json
import sys
from unittest.mock import MagicMock

import httpx2
import pytest

sys.modules["_init_path"] = MagicMock()

from .. import update_stale_ocaid_references

S3_KEYS = {"s3_key": "key", "s3_secret": "secret"}
SCRAPE_URL = "https://archive.org/services/search/v1/scrape"


def _install(monkeypatch, handler):
    seen: list[httpx2.Request] = []
    responses: list[httpx2.Response] = []
    sleeps: list[float] = []

    def wrapped(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        response = handler(request, len(seen))
        responses.append(response)
        return response

    monkeypatch.setattr(update_stale_ocaid_references.httpx2, "HTTPTransport", lambda: httpx2.MockTransport(wrapped))
    monkeypatch.setattr(update_stale_ocaid_references.time, "sleep", sleeps.append)
    return seen, responses, sleeps


def _scrape_response(cursor=None, items=()):
    payload = {"items": items}
    if cursor is not None:
        payload["cursor"] = cursor
    return httpx2.Response(200, json=payload)


def test_session_configuration():
    with update_stale_ocaid_references.create_session_with_retries() as session:
        assert isinstance(session._transport, update_stale_ocaid_references._RetryTransport)
        assert session.follow_redirects is True
        assert session.max_redirects == 5
        assert session.trust_env is True


def test_get_dark_ol_editions_paginates_and_reuses_session(monkeypatch, tmp_path):
    seen, _, sleeps = _install(
        monkeypatch,
        lambda request, n: _scrape_response(
            cursor="next" if n == 1 else None,
            items=[{"identifier": f"dark{n}", "openlibrary_edition": n}],
        ),
    )
    statefile = tmp_path / "state.json"
    editions = update_stale_ocaid_references.get_dark_ol_editions(S3_KEYS, since="2025-03", statefile=str(statefile))

    assert editions == {"/books/1": {"identifier": "dark1", "openlibrary_edition": 1}, "/books/2": {"identifier": "dark2", "openlibrary_edition": 2}}
    assert json.loads(statefile.read_text()) == editions
    assert len(seen) == 2
    assert "cursor" not in seen[0].url.params
    assert seen[1].url.params["cursor"] == "next"
    assert seen[0].headers["authorization"] == "LOW key:secret"
    assert seen[0].url.params["scope"] == "dark"
    assert seen[0].url.params["service"] == "metadata__dark"
    assert "curatedate:[2025-03 TO *]" in seen[0].url.params["q"]
    assert seen[0].extensions["timeout"] == {"connect": 60, "read": 60, "write": 60, "pool": 60}
    assert sleeps == []


def test_get_dark_ol_editions_invalid_s3_keys():
    with pytest.raises(ValueError, match="Invalid S3 keys"):
        update_stale_ocaid_references.get_dark_ol_editions({})


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_status_retries_then_succeeds(monkeypatch, status):
    seen, responses, sleeps = _install(monkeypatch, lambda request, n: httpx2.Response(status) if n <= 2 else _scrape_response(cursor=None))
    assert update_stale_ocaid_references.get_dark_ol_editions(S3_KEYS) == {}
    assert len(seen) == 3
    assert sleeps == [2.0]
    assert all(r.is_closed for r in responses[:2])


def test_status_retries_exhausted(monkeypatch):
    seen, responses, sleeps = _install(monkeypatch, lambda request, n: httpx2.Response(503))
    with pytest.raises(httpx2.HTTPStatusError):
        update_stale_ocaid_references.get_dark_ol_editions(S3_KEYS)
    assert len(seen) == 6
    assert sleeps == [2.0, 4.0, 8.0, 16.0]
    assert all(r.is_closed for r in responses)


def test_retry_after_header_is_honored(monkeypatch):
    seen, _, sleeps = _install(
        monkeypatch,
        lambda request, n: httpx2.Response(503, headers={"Retry-After": "3"}) if n == 1 else _scrape_response(cursor=None),
    )
    assert update_stale_ocaid_references.get_dark_ol_editions(S3_KEYS) == {}
    assert len(seen) == 2
    assert sleeps == [3.0]


@pytest.mark.parametrize("error", [httpx2.ConnectError, httpx2.ConnectTimeout, httpx2.ReadError, httpx2.ReadTimeout, httpx2.ProtocolError])
def test_transport_errors_retried_then_succeeds(monkeypatch, error):
    def handler(request, n):
        if n <= 2:
            raise error("transient")
        return _scrape_response(cursor=None)

    seen, _, sleeps = _install(monkeypatch, handler)
    assert update_stale_ocaid_references.get_dark_ol_editions(S3_KEYS) == {}
    assert len(seen) == 3
    assert sleeps == [2.0]


def test_transport_errors_exhausted(monkeypatch):
    def handler(request, n):
        raise httpx2.ReadTimeout("slow")

    seen, _, sleeps = _install(monkeypatch, handler)
    with pytest.raises(httpx2.ReadTimeout):
        update_stale_ocaid_references.get_dark_ol_editions(S3_KEYS)
    assert len(seen) == 6
    assert sleeps == [2.0, 4.0, 8.0, 16.0]


def test_non_retryable_status_is_not_retried(monkeypatch):
    seen, _, sleeps = _install(monkeypatch, lambda request, n: httpx2.Response(404))
    with pytest.raises(httpx2.HTTPStatusError):
        update_stale_ocaid_references.get_dark_ol_editions(S3_KEYS)
    assert len(seen) == 1
    assert sleeps == []


def test_status_retries_are_limited_to_allowed_methods(monkeypatch):
    seen, _, sleeps = _install(monkeypatch, lambda request, n: httpx2.Response(503))
    with update_stale_ocaid_references.create_session_with_retries() as session:
        response = session.post(SCRAPE_URL, timeout=60)
    assert response.status_code == 503
    assert len(seen) == 1
    assert sleeps == []


def test_redirect_limit_matches_urllib3_retry(monkeypatch):
    seen, responses, _ = _install(monkeypatch, lambda request, n: httpx2.Response(302, headers={"Location": SCRAPE_URL}))
    with update_stale_ocaid_references.create_session_with_retries() as session, pytest.raises(httpx2.TooManyRedirects):
        session.get(SCRAPE_URL, timeout=60)
    assert len(seen) == 6
    assert all(r.is_closed for r in responses)
