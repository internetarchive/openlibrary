import httpx2
import pytest

from scripts.providers.import_wikisource import fetch_until_successful


def test_fetch_until_successful_returns_json(monkeypatch):
    seen = []

    def fake_get(url, **kwargs):
        seen.append((url, kwargs))
        return httpx2.Response(200, json={"ok": True}, request=httpx2.Request("GET", url))

    monkeypatch.setattr("scripts.providers.import_wikisource.httpx2.get", fake_get)
    assert fetch_until_successful("https://example.test/x") == {"ok": True}
    assert seen == [("https://example.test/x", {"timeout": None, "follow_redirects": True})]


def test_fetch_until_successful_retries_on_transient_http_error(monkeypatch):
    sleeps = []
    calls = {"n": 0}

    def fake_get(url, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx2.ConnectError("boom")
        request = httpx2.Request("GET", url)
        if calls["n"] == 2:
            response = httpx2.Response(503, request=request)
            raise httpx2.HTTPStatusError("svc", request=request, response=response)
        return httpx2.Response(200, json={"ok": True}, request=request)

    monkeypatch.setattr("scripts.providers.import_wikisource.httpx2.get", fake_get)
    monkeypatch.setattr("scripts.providers.import_wikisource.time.sleep", sleeps.append)
    assert fetch_until_successful("https://example.test/x") == {"ok": True}
    assert calls["n"] == 3
    assert sleeps == [10, 10]


def test_fetch_until_successful_raises_system_exit_on_non_retryable_error(monkeypatch):
    def fake_get(url, **kwargs):
        request = httpx2.Request("GET", url)
        response = httpx2.Response(404, request=request)
        raise httpx2.HTTPStatusError("not found", request=request, response=response)

    monkeypatch.setattr("scripts.providers.import_wikisource.httpx2.get", fake_get)
    with pytest.raises(SystemExit):
        fetch_until_successful("https://example.test/x")


def test_fetch_until_successful_exhaustion(monkeypatch):
    sleeps = []

    def fake_get(url, **kwargs):
        raise httpx2.ConnectError("boom")

    monkeypatch.setattr("scripts.providers.import_wikisource.httpx2.get", fake_get)
    monkeypatch.setattr("scripts.providers.import_wikisource.time.sleep", sleeps.append)
    with pytest.raises(SystemExit, match="could not fetch"):
        fetch_until_successful("https://example.test/x")
    assert sleeps == [10, 10, 10, 10, 10]
