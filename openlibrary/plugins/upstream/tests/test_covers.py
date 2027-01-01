"""Tests for coverstore upload requests in openlibrary.plugins.upstream.covers."""

import io
from unittest import mock

import httpx2
import pytest
import requests
import web
from prometheus_client import REGISTRY

from openlibrary.plugins.upstream import covers

UPLOAD_URL = "http://coverstore.test/books/upload2"


@pytest.fixture(autouse=True)
def coverstore_url(monkeypatch):
    monkeypatch.setattr(covers, "get_coverstore_url", lambda: "//coverstore.test")


def make_response(status_code=200, content=b'{"id": 42}', url=UPLOAD_URL):
    return httpx2.Response(status_code, content=content, request=httpx2.Request("POST", url))


def multipart_parts(body: bytes, content_type: str) -> dict[str, bytes]:
    boundary = content_type.split("boundary=")[1].encode()
    chunks = body.removeprefix(b"\r\n").split(b"--" + boundary)[1:-1]
    return {part.split(b'"')[1].decode(): part.removesuffix(b"\r\n") for part in chunks if b'name="' in part}


def call_count(call: str, outcome: str) -> float:
    return REGISTRY.get_sample_value("ol_backend_call_seconds_count", {"server": covers.server_timing._server, "call": call, "outcome": outcome}) or 0


def test_upload_from_url_sends_exact_multipart_payload(monkeypatch):
    post = mock.Mock(return_value=make_response())
    monkeypatch.setattr(covers.httpx2, "post", post)

    result = covers.upload_to_coverstore(
        "books",
        "OL1M",
        source_url="https://example.com/cover.jpg",
        author_key="/people/bot",
        ip="127.0.0.1",
    )

    assert result == web.storage({"id": 42})
    assert post.call_args.args == (UPLOAD_URL,)
    assert post.call_args.kwargs["timeout"] == 30
    assert post.call_args.kwargs["follow_redirects"] is True

    request = httpx2.Request("POST", UPLOAD_URL, files=post.call_args.kwargs["files"])
    assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
    parts = multipart_parts(request.read(), request.headers["content-type"])
    assert parts == {
        "author": b'\r\nContent-Disposition: form-data; name="author"\r\n\r\n/people/bot',
        "source_url": b'\r\nContent-Disposition: form-data; name="source_url"\r\n\r\nhttps://example.com/cover.jpg',
        "olid": b'\r\nContent-Disposition: form-data; name="olid"\r\n\r\nOL1M',
        "ip": b'\r\nContent-Disposition: form-data; name="ip"\r\n\r\n127.0.0.1',
    }


@pytest.mark.parametrize(
    ("file_name", "expected_filename", "expected_type"),
    [
        ("/tmp/cover.png", "cover.png", "image/png"),
        (7, "data", "application/octet-stream"),
    ],
)
def test_upload_from_file_preserves_requests_payload_contract(monkeypatch, file_name, expected_filename, expected_type):
    post = mock.Mock(return_value=make_response())
    monkeypatch.setattr(covers.httpx2, "post", post)

    fileobj = io.BytesIO(b"\x89PNG\r\n\x1a\nimage-data")
    fileobj.name = file_name
    covers.upload_to_coverstore("books", "OL1M", data=fileobj, source_url="https://example.com/cover.jpg")

    kwargs = post.call_args.kwargs
    request = httpx2.Request("POST", UPLOAD_URL, files=kwargs["files"])
    parts = multipart_parts(request.read(), request.headers["content-type"])

    fileobj.seek(0)
    expected = requests.Request(
        "POST",
        UPLOAD_URL,
        data={"author": None, "source_url": "https://example.com/cover.jpg", "olid": "OL1M", "ip": None},
        files={"data": fileobj},
    ).prepare()
    expected_parts = multipart_parts(expected.body, expected.headers["Content-Type"])
    assert expected_parts.keys() == parts.keys() == {"source_url", "olid", "data"}
    assert expected_parts["source_url"] == parts["source_url"]
    assert expected_parts["olid"] == parts["olid"]
    assert f'Content-Disposition: form-data; name="data"; filename="{expected_filename}"'.encode() in parts["data"]
    assert f"\r\nContent-Type: {expected_type}\r\n".encode() in parts["data"]
    assert parts["data"].endswith(b"\r\n\r\n\x89PNG\r\n\x1a\nimage-data")


def test_upload_follows_redirects(monkeypatch):
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        if request.url.path == "/books/upload2":
            return httpx2.Response(302, headers={"Location": UPLOAD_URL + "-final"})
        return httpx2.Response(200, content=b'{"id": 99}')

    def fake_post(url, **kwargs):
        with httpx2.Client(transport=httpx2.MockTransport(handler)) as client:
            return client.post(url, **kwargs)

    monkeypatch.setattr(covers.httpx2, "post", fake_post)
    assert covers.upload_to_coverstore("books", "OL1M") == web.storage({"id": 99})
    assert seen == [("POST", "/books/upload2"), ("GET", "/books/upload2-final")]


def test_upload_handles_invalid_json_and_http_status_without_raising(monkeypatch):
    outcomes = ("ok", "error", "timeout")
    before = {outcome: call_count("coverstore-upload", outcome) for outcome in outcomes}

    monkeypatch.setattr(covers.httpx2, "post", mock.Mock(return_value=make_response(200, b"<html>not json</html>")))
    result = covers.upload_to_coverstore("books", "OL1M")
    assert result["unavailable"] is True
    assert "Expecting value" in result["error"]

    monkeypatch.setattr(covers.httpx2, "post", mock.Mock(return_value=make_response(503, b'{"error": "down"}')))
    assert covers.upload_to_coverstore("books", "OL1M") == web.storage({"error": "down"})

    assert {outcome: call_count("coverstore-upload", outcome) - before[outcome] for outcome in outcomes} == {
        "ok": 1,
        "error": 1,
        "timeout": 0,
    }


@pytest.mark.parametrize("error", [httpx2.ConnectError("refused"), httpx2.ReadTimeout("timed out")])
def test_upload_handles_transport_failures(monkeypatch, error):
    outcomes = ("ok", "error", "timeout")
    before = {outcome: call_count("coverstore-upload", outcome) for outcome in outcomes}

    monkeypatch.setattr(covers.httpx2, "post", mock.Mock(side_effect=error))
    result = covers.upload_to_coverstore("books", "OL1M")
    assert result["unavailable"] is True
    assert str(error) in result["error"]

    expected_outcome = "timeout" if isinstance(error, httpx2.TimeoutException) else "error"
    assert {outcome: call_count("coverstore-upload", outcome) - before[outcome] for outcome in outcomes} == {
        "ok": 0,
        "error": int(expected_outcome == "error"),
        "timeout": int(expected_outcome == "timeout"),
    }
