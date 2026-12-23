"""Tests for the FastAPI → web.py fallback proxy (openlibrary/fastapi/proxy.py)."""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import httpx2
import pytest
from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient

from openlibrary.fastapi.proxy import StatelessCookieJar, _new_async_session, _rebase_redirect, proxy_to_webpy


def _make_app():
    app = FastAPI()

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"])
    async def fallback(request: Request) -> Response:
        return await proxy_to_webpy(request)

    return app


class FakeResponse:
    """Stand-in for an httpx2 response with a streamed body."""

    def __init__(self, chunks, status_code=200, headers=None, events=None):
        self.chunks = chunks
        self.status_code = status_code
        self.headers = headers or {}
        self.events = events if events is not None else []

    async def aiter_bytes(self):
        for chunk in self.chunks:
            self.events.append(f"chunk:{chunk!r}")
            yield chunk
        self.events.append("body-done")

    async def aclose(self):
        self.events.append("resp-closed")


class FakeClient:
    """Stand-in for httpx2.AsyncClient that records how the request was sent."""

    def __init__(self, response):
        self.response = response
        self.build_kwargs = {}
        self.stream = None
        self.closed = False

    def build_request(self, **kwargs):
        self.build_kwargs = kwargs
        return MagicMock()

    async def send(self, request, *, stream=False):
        self.stream = stream
        return self.response

    async def aclose(self):
        self.closed = True


@contextmanager
def _proxy_client(fake_client, raise_server_exceptions=True):
    """TestClient for the proxy handler with the shared client patched out.

    The patch must stay active for the whole request, so this is a context
    manager rather than a plain factory.
    """
    with (
        patch("openlibrary.fastapi.proxy.get_async_session", return_value=fake_client),
        TestClient(_make_app(), raise_server_exceptions=raise_server_exceptions) as client,
    ):
        yield client


def test_request_body_is_streamed_not_buffered():
    """The request body must be passed as an async stream, and the upstream read with stream=True."""
    fake_client = FakeClient(FakeResponse([b"ok"]))

    with _proxy_client(fake_client) as client:
        response = client.post("/books", content=b"some payload")

    assert response.status_code == 200
    assert response.content == b"ok"
    # Not a pre-read body: an async iterable (request.stream()), not bytes.
    assert hasattr(fake_client.build_kwargs["content"], "__aiter__")
    assert fake_client.stream is True


def test_no_body_is_sent_when_the_request_has_none():
    """An empty stream would go out as a chunked body, which web.py doesn't read."""
    fake_client = FakeClient(FakeResponse([b"ok"]))

    with _proxy_client(fake_client) as client:
        client.get("/books/OL1M")

    assert fake_client.build_kwargs["content"] is None


def test_response_body_is_streamed_and_closed_afterwards():
    """Chunks are yielded in order, and the upstream response is closed only after the body is consumed."""
    events = []
    chunks = [b"chunk-1,", b"chunk-2,", b"chunk-3"]
    fake_client = FakeClient(FakeResponse(chunks, events=events))

    with _proxy_client(fake_client) as client:
        response = client.get("/books/OL1M")

    assert response.content == b"chunk-1,chunk-2,chunk-3"
    # The generator's finally must run after the last chunk, never before.
    assert events == [f"chunk:{c!r}" for c in chunks] + ["body-done", "resp-closed"]
    # The shared per-event-loop client must survive the request.
    assert fake_client.closed is False


def test_hop_by_hop_headers_are_filtered():
    """content-length/encoding, transfer-encoding and x-served-by must not leak through."""
    upstream_headers = {
        "content-length": "7",
        "content-encoding": "gzip",
        "transfer-encoding": "chunked",
        "x-served-by": "web.py",
        "content-type": "text/plain",
    }
    fake_client = FakeClient(FakeResponse([b"abcdefg"], headers=upstream_headers))

    with _proxy_client(fake_client) as client:
        response = client.get("/")

    assert response.headers["content-type"] == "text/plain"
    assert "content-length" not in response.headers
    assert "content-encoding" not in response.headers
    assert "transfer-encoding" not in response.headers
    assert "location" not in response.headers  # no empty Location header when upstream sends none
    assert response.headers["x-served-by"] == "web.py"
    assert response.headers["x-proxied-by"] == "FastAPI"


@pytest.mark.parametrize("status_code", [201, 301, 302, 303, 307, 308])
def test_location_is_rewritten_to_client_host(status_code: int):
    """Any Location pointing at the internal web.py URL must point back at the public host."""
    fake_client = FakeClient(
        FakeResponse(
            [b""],
            status_code=status_code,
            headers={"location": "http://web:8080/books/OL1M"},
        )
    )

    with _proxy_client(fake_client) as client:
        response = client.get("/books/OL1M", follow_redirects=False)

    assert response.status_code == status_code
    assert response.headers["location"] == "http://testserver/books/OL1M"


@pytest.mark.parametrize(
    ("upstream_location", "request_headers", "expected_location"),
    [
        pytest.param(
            "https://web:8080/books/OL1M",
            {},
            "http://testserver/books/OL1M",
            id="https-upstream-no-forwarded-headers",
        ),
        pytest.param(
            "https://web:8080/books/OL1M",
            {"X-Scheme": "https"},
            "https://testserver/books/OL1M",
            id="x-scheme-https-rewrites-to-https",
        ),
        pytest.param(
            "http://web:8080/books/OL1M",
            {"X-Forwarded-Proto": "https"},
            "https://testserver/books/OL1M",
            id="x-forwarded-proto-https-rewrites-to-https",
        ),
        pytest.param(
            "https://archive.org/services/img/OL1M",
            {"X-Scheme": "https"},
            "https://archive.org/services/img/OL1M",
            id="non-webpy-absolute-location-untouched",
        ),
        pytest.param(
            "HTTP://WEB:8080/books/OL1M",
            {},
            "http://testserver/books/OL1M",
            id="case-insensitive-upstream-origin-rebased",
        ),
        pytest.param(
            "/account/login?redirect=http://web:8080/works/OL1W",
            {},
            "/account/login?redirect=http://web:8080/works/OL1W",
            id="webpy-url-in-query-param-untouched",
        ),
    ],
)
def test_location_scheme_matches_client_facing_scheme(upstream_location, request_headers, expected_location):
    """The rewritten Location must use the client-facing scheme (https on testing, http locally)."""
    fake_client = FakeClient(FakeResponse([b""], status_code=302, headers={"location": upstream_location}))

    with _proxy_client(fake_client) as client:
        response = client.get("/books/OL1M", headers=request_headers, follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == expected_location


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        pytest.param("http://web:8080/works/OL1W", "https://ol.org/works/OL1W", id="http-rebased"),
        pytest.param("https://web:8080/works/OL1W", "https://ol.org/works/OL1W", id="https-rebased"),
        pytest.param("HTTP://WEB:8080/works/OL1W", "https://ol.org/works/OL1W", id="case-insensitive-rebased"),
        pytest.param("http://web:8080?a=1#frag", "https://ol.org?a=1#frag", id="query-and-fragment-preserved"),
        pytest.param("/login?redirect=http://web:8080/works/OL1W", "/login?redirect=http://web:8080/works/OL1W", id="query-param-substring-untouched"),
        pytest.param("/static/http://web:8080/logo.png", "/static/http://web:8080/logo.png", id="path-substring-untouched"),
        pytest.param("http://web:8080.evil.com/works/OL1W", "http://web:8080.evil.com/works/OL1W", id="lookalike-host-untouched"),
        pytest.param("http://user@web:8080/works/OL1W", "http://user@web:8080/works/OL1W", id="userinfo-netloc-untouched"),
        pytest.param("https://archive.org/works/OL1W", "https://archive.org/works/OL1W", id="other-host-untouched"),
        pytest.param("/works/OL1W", "/works/OL1W", id="relative-untouched"),
    ],
)
def test_rebase_redirect(location, expected):
    """Only Locations whose authority is exactly web.py's may be rebased; everything else passes through."""
    assert _rebase_redirect(location, "https", "ol.org") == expected


def test_upstream_failure_propagates():
    """If the upstream request fails, the error propagates and the shared client survives."""

    class FailingClient(FakeClient):
        async def send(self, request, *, stream=False):
            raise ConnectionError("upstream down")

    fake_client = FailingClient(FakeResponse([b""]))

    with _proxy_client(fake_client, raise_server_exceptions=False) as client:
        response = client.get("/")

    assert response.status_code == 500
    assert fake_client.closed is False


def test_multiple_set_cookie_headers_are_forwarded():
    """All upstream Set-Cookie headers must reach the client, not only the last one."""

    upstream_headers = httpx2.Headers(
        [
            ("content-type", "text/plain"),
            ("set-cookie", "session=abc; Path=/"),
            ("set-cookie", "pd=; expires=Fri, 04 Sep 2026 23:22:48 GMT; Path=/"),
            ("set-cookie", "s3=xyz; Expires=Wed, 21 Oct 2026 07:28:00 GMT; Path=/; Secure"),
        ]
    )
    fake_client = FakeClient(FakeResponse([b"ok"], headers=upstream_headers))

    with _proxy_client(fake_client) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert response.headers.get_list("set-cookie") == upstream_headers.get_list("set-cookie")


def test_stateless_cookie_jar_does_not_store_cookies():
    """The shared client must not save upstream cookies for the next request."""

    jar = StatelessCookieJar()
    jar.set_cookie("anything")
    assert len(list(jar)) == 0
    jar.extract_cookies("response", "request")
    assert len(list(jar)) == 0


def test_cookie_header_is_forwarded_without_cookies_param():
    """The raw Cookie header must pass through headers, not a separate cookies arg."""
    fake_client = FakeClient(FakeResponse([b"ok"]))

    with _proxy_client(fake_client) as client:
        response = client.get("/", headers={"Cookie": "session=abc; s3=xyz"})

    assert response.status_code == 200
    assert "cookies" not in fake_client.build_kwargs
    sent_headers = {k.lower(): v for k, v in fake_client.build_kwargs["headers"].items()}
    assert sent_headers["cookie"] == "session=abc; s3=xyz"


def test_upstream_cookies_do_not_leak_to_the_next_visitor():
    """A login through the proxy must not log in the next anonymous visitor.

    The client is shared by every proxied request, so an upstream Set-Cookie it
    kept would be attached to the next request arriving without a Cookie header.
    This drives the real client from `_new_async_session`, so dropping its cookie
    jar fails here rather than only in the jar's own unit test.
    """
    seen_cookie_headers = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen_cookie_headers.append(request.headers.get("cookie"))
        return httpx2.Response(200, headers={"set-cookie": "session=someone-elses; Path=/"}, content=b"ok")

    real_client = _new_async_session(transport=httpx2.MockTransport(handler))

    with _proxy_client(real_client) as client:
        client.post("/account/login", content=b"")
        client.cookies.clear()  # a different visitor, with no session of their own
        client.get("/")

    assert seen_cookie_headers == [None, None]
    assert not list(real_client.cookies.jar)
