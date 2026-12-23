"""Serve web.py's routes from inside the FastAPI process, so local dev needs no separate web.py server.

An alternative to proxy.py, which forwards the same requests to the web container.
"""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

import anyio
from fastapi import Response

from infogami import config
from infogami.utils import delegate

if TYPE_CHECKING:
    from fastapi import Request


# One request at a time, like a production web.py worker. Every extra thread also holds its own database connections and memory.
WEBPY_THREAD = anyio.CapacityLimiter(1)


async def serve_webpy(request: Request) -> Response:
    """Answer the request with web.py, on a worker thread so that it doesn't block the event loop."""
    body = await request.body()
    environ = {f"HTTP_{name.upper().replace('-', '_')}": value for name, value in request.headers.items()} | {
        "REQUEST_METHOD": request.method,
        # WSGI strings hold bytes as latin-1
        "PATH_INFO": request.scope["path"].encode().decode("latin-1"),
        "QUERY_STRING": request.scope["query_string"].decode("latin-1"),
        "CONTENT_TYPE": request.headers.get("content-type", ""),
        # The body is already read, so a chunked request has a known length too
        "CONTENT_LENGTH": str(len(body)),
        "REMOTE_ADDR": request.client.host if request.client else "",
        "wsgi.url_scheme": request.url.scheme,
        "wsgi.input": io.BytesIO(body),
    }

    def call_webpy() -> Response:
        started: list = []
        wsgi_app = delegate.app.wsgifunc(*config.middleware)
        # Read to the end on this thread: web.py keeps the request in thread-locals until the body is consumed
        content = b"".join(wsgi_app(environ, lambda *args: started.extend(args)))
        status, headers = started
        response = Response(content, status_code=int(status.split()[0]))
        for name, value in headers:
            if name.lower() != "content-length":
                response.headers.append(name, value)
        response.headers["X-Served-By"] = "web.py"
        return response

    return await anyio.to_thread.run_sync(call_webpy, limiter=WEBPY_THREAD)
