"""ASGI entry point for the coverstore server.

Handlers that make outbound HTTP calls are ``async def`` so those calls don't
hold a worker; the web.py database and filesystem calls they also make are
still blocking, and run on the event loop. Keeping the worker count modest is
what bounds the cost of that -- see the covers service in
compose.production.yaml.
"""

from __future__ import annotations

import logging
import os

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from prometheus_fastapi_instrumentator import Instrumentator
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from openlibrary.utils import saturation_metrics, server_timing
from openlibrary.utils.legacy_db import install_connection_recovery

logger = logging.getLogger("openlibrary.coverstore.asgi_app")

# Kept in sync with the allow_* arguments to CORSMiddleware below.
CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
    "Access-Control-Max-Age": str(3600 * 24),
}


def create_app(configfile: str | None = None) -> FastAPI:
    install_connection_recovery()
    from openlibrary.coverstore import code, server
    from openlibrary.utils import prometheus_multiprocess

    if configfile := configfile or os.getenv("COVERSTORE_CONFIG"):
        server.setup(configfile)

    app = FastAPI(
        title="Open Library Covers API",
        description="Serves and stores the book, author and work cover images behind covers.openlibrary.org.",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        strict_content_type=False,  # See: https://fastapi.tiangolo.com/advanced/strict-content-type/
        lifespan=lambda app: saturation_metrics.sampling(),
    )

    @app.middleware("http")
    async def cors_everything(request: Request, call_next):
        """Fill the two gaps between CORSProcessor(cors_everything=True) and CORSMiddleware.

        CORSMiddleware only acts on requests carrying an Origin, but web.py answered
        every request with `Access-Control-Allow-Origin: *`. Sending it unconditionally
        also keeps caches honest: a response stored from an Origin-less request would
        otherwise be replayed, without the header, to a cross-origin one.
        """
        if request.method == "OPTIONS":
            # CORSMiddleware has already answered anything shaped like a preflight.
            return Response(status_code=200, headers=CORS_HEADERS)

        response = await call_next(request)
        for header, value in CORS_HEADERS.items():
            response.headers.setdefault(header, value)
        return response

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["GET", "HEAD", "OPTIONS"],
        max_age=3600 * 24,
    )

    # nginx terminates TLS and proxies to us over plain http, so without this
    # request.url.scheme is http and the archive.org redirects go out as http://
    # links that a browser on an https page blocks. Requires covers_nginx.conf to
    # send X-Forwarded-Proto.
    app.add_middleware(ProxyHeadersMiddleware, trusted_hosts="*")

    Instrumentator(
        should_group_status_codes=False,
        excluded_handlers=["/health", "/metrics"],
    ).instrument(app)
    prometheus_multiprocess.expose(app)
    app.add_middleware(saturation_metrics.InFlightMiddleware)
    server_timing.set_server("covers")
    server_timing.install_legacy_bridge()  # times the web.py database queries

    @app.api_route("/health", methods=["GET", "HEAD"], include_in_schema=False)
    def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(code.router)

    return app
