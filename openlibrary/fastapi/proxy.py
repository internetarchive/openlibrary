"""Proxy module for forwarding requests from FastAPI to web.py during local development."""

from __future__ import annotations

from http.cookiejar import CookieJar
from typing import TYPE_CHECKING
from urllib.parse import urlsplit, urlunsplit

import httpx2
from fastapi.responses import StreamingResponse

from openlibrary.utils import server_timing
from openlibrary.utils.async_utils import cache_per_event_loop

if TYPE_CHECKING:
    from fastapi import Request, Response

# web.py's host as the proxy addresses it (see the upstream URL below).
WEBPY_NETLOC = "web:8080"


class StatelessCookieJar(CookieJar):
    """Prevent httpx2 from storing upstream Set-Cookie headers in the shared client."""

    def extract_cookies(self, response, request):
        pass

    def set_cookie(self, cookie):
        pass


def _new_async_session(transport: httpx2.AsyncBaseTransport | None = None) -> httpx2.AsyncClient:
    """Build the client used to proxy to web.py; tests inject a transport.

    No timeout: that would set a global OpenLibrary timeout for all requests,
    which this code shouldn't handle.
    """
    return httpx2.AsyncClient(
        follow_redirects=False,
        timeout=None,
        cookies=StatelessCookieJar(),
        transport=transport,
    )


get_async_session = cache_per_event_loop(_new_async_session)


def _rebase_redirect(location: str, client_scheme: str, client_netloc: str) -> str:
    """Rebase a Location that points at web.py's internal origin onto the public one.

    Only the scheme and netloc are swapped, so URLs whose authority is not exactly
    web.py's are returned untouched. In particular, "web:8080" appearing in a path
    or query param is left alone, as are lookalike hosts like web:8080.evil.com
    (rebasing those would hand out a redirect to an attacker's domain).
    """
    parts = urlsplit(location)
    if parts.netloc.lower() != WEBPY_NETLOC or parts.scheme not in ("http", "https"):
        return location
    return urlunsplit(parts._replace(scheme=client_scheme, netloc=client_netloc))


def _get_set_cookies(headers) -> list[str]:
    """Return all Set-Cookie values from httpx2 headers or plain-dict test doubles."""
    get_list = getattr(headers, "get_list", None)
    if callable(get_list):
        return get_list("set-cookie")
    value = headers.get("set-cookie") if hasattr(headers, "get") else None
    if not value:
        return []
    return value if isinstance(value, list) else [value]


async def proxy_to_webpy(request: Request) -> Response:
    """Forward request to web.py on http://web:8080."""
    url = f"http://{WEBPY_NETLOC}{request.url.path}"
    if request.url.query:
        url += f"?{request.url.query}"

    headers = dict(request.headers)
    headers.pop("host", None)

    # An empty stream is still sent as a chunked body. web.py leaves that unread, so the kernel
    # resets the connection when web.py closes it, which can cut off the end of the page.
    has_body = "content-length" in headers or "transfer-encoding" in headers

    client = get_async_session()
    # Time until web.py's response headers arrive; the body streams afterwards.
    with server_timing.timed("webpy-proxy") as call:
        resp = await client.send(
            client.build_request(
                method=request.method,
                url=url,
                headers=headers,
                content=request.stream() if has_body else None,
            ),
            stream=True,
        )
        call.failed = resp.status_code >= 500
    excluded = {"content-encoding", "transfer-encoding", "content-length", "x-served-by", "set-cookie"}
    filtered_headers = {k: v for k, v in resp.headers.items() if k.lower() not in excluded}
    filtered_headers["X-Proxied-By"] = "FastAPI"
    filtered_headers["X-Served-By"] = "web.py"

    if location := resp.headers.get("location", ""):
        # web.py builds absolute redirects from the Host header + wsgi.url_scheme
        # (X-Scheme), which we forward, so it may emit http:// or https://web:8080.
        # Rebase both onto the client-facing origin, e.g. https://testing.openlibrary.org.
        client_scheme = request.headers.get("x-forwarded-proto") or request.headers.get("x-scheme") or request.url.scheme
        location = _rebase_redirect(location, client_scheme, request.headers.get("host", "localhost:8080"))
        filtered_headers["location"] = location

    async def stream_body():
        try:
            async for chunk in resp.aiter_bytes():
                yield chunk
        finally:
            # The response is consumed after this handler returns, so it must
            # stay alive via the closure until then. The client is shared
            # (per-event-loop) and must not be closed here.
            await resp.aclose()

    response = StreamingResponse(stream_body(), status_code=resp.status_code, headers=filtered_headers)

    # 2. Append all cookies cleanly so none are dropped
    for cookie in _get_set_cookies(resp.headers):
        response.headers.append("set-cookie", cookie)

    return response
