from __future__ import annotations

import logging
import os
import re
import sys
from contextlib import asynccontextmanager
from importlib import import_module
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from prometheus_fastapi_instrumentator import Instrumentator
from sentry_sdk import set_tag
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

import infogami
from openlibrary.core import async_cache
from openlibrary.core.env import get_deployment_name, get_ol_env
from openlibrary.fastapi import proxy, webpy_in_process
from openlibrary.fastapi.bucket_files import TrendingCORSMiddleware
from openlibrary.fastapi.middleware.experiments import ABTestingMiddleware
from openlibrary.fastapi.middleware.server_timing import add_server_timing
from openlibrary.fastapi.shared.site_page import solr_unavailable_handler
from openlibrary.settings import get_settings
from openlibrary.utils import csp, prometheus, prometheus_multiprocess, saturation_metrics, server_timing
from openlibrary.utils.legacy_db import install_connection_recovery
from openlibrary.utils.request_context import set_context_from_fastapi
from openlibrary.utils.sentry import Sentry, init_sentry
from openlibrary.utils.solr import SolrUnavailableError

logger = logging.getLogger("openlibrary.asgi_app")
STATIC_ROOT = Path(__file__).resolve().parent.parent / "static"


# ---- Legacy loader (mirrors scripts/openlibrary-server) --------------------


def _setup_env() -> None:
    os.environ.setdefault("PYTHON_EGG_CACHE", "/tmp/.python-eggs")
    os.environ.setdefault("REAL_SCRIPT_NAME", "")


def _https_middleware(app):
    def wrapper(environ, start_response):
        if environ.get("HTTP_X_SCHEME") == "https":
            environ["wsgi.url_scheme"] = "https"
        return app(environ, start_response)

    return wrapper


def _load_legacy_wsgi():
    """Initialize the parts of the legacy app that FastAPI uses.

    This function does not return a WSGI callable; it is called for its side effects only.
    """
    from infogami import config

    # match scripts/openlibrary-server behavior
    from infogami.utils import delegate as _delegate  # noqa: F401 - side-effects
    from openlibrary.config import load_infogami_config

    config.plugin_path += ["openlibrary.plugins"]

    # Unset or empty, there is no config file: never fall back to conf/openlibrary.yml, which is for local dev.
    load_infogami_config(os.environ.get("OL_CONFIG") or None)

    config.middleware.append(_https_middleware)

    if get_ol_env().WEBPY_IN_PROCESS:
        infogami._setup()
    else:
        _setup_models_and_infobase()


def _setup_models_and_infobase() -> None:
    """What FastAPI needs from infogami._setup(), which also loads the Templetor templates.

    FastAPI renders with Jinja only: a Templetor template rendered in this process fails.
    """
    from openlibrary.core.lists import model as list_models
    from openlibrary.plugins.upstream import models

    # Registers the model and changeset classes that Infobase returns objects as
    models.setup()
    list_models.register_models()

    from openlibrary.plugins.openlibrary.connection import update_infobase_config

    # Loads the database settings and sets up Infobase now, so the startup pool has them.
    # Otherwise the first request would do it. This also configures logging.
    update_infobase_config()

    from infogami.utils import delegate

    # Code on this thread, where async routes run, still reads web.ctx: without a fake web.py request,
    # register_exception() raises. It also turns off Infobase permission checks on this thread.
    delegate.fakeload()


# ---- FastAPI app -----------------------------------------------------------


def setup_i18n(app: FastAPI):
    """Sets up i18n middleware for FastAPI to set request.state.lang based on language preferences.
    Keep in sync with
    https://github.com/internetarchive/infogami/blob/58be1edd4cd2c834cf8272993f377afd4777ed8b/infogami/utils/i18n.py#L130-L164
    """

    def parse_lang_header(request: Request) -> str | None:
        """Parses HTTP Accept-Language header."""
        accept_language = request.headers.get("accept-language", "")
        if not accept_language:
            return None

        # Split by comma and optional whitespace
        re_accept_language = re.compile(r",\s*")
        tokens = re_accept_language.split(accept_language)

        # Take just the language part (e.g., 'en' from 'en-gb;q=0.8')
        langs = [t[:2] for t in tokens if t and not t.startswith("*")]
        return langs[0] if langs else None

    def parse_lang_cookie(request: Request) -> str | None:
        """Parses HTTP_LANG cookie."""
        return request.cookies.get("HTTP_LANG")

    def parse_query_string(request: Request) -> str | None:
        """Parses lang query parameter."""
        return request.query_params.get("lang")

    @app.middleware("http")
    async def i18n_middleware(request: Request, call_next):
        """Middleware to set request.state.lang based on language preferences."""
        lang = parse_query_string(request) or parse_lang_cookie(request) or parse_lang_header(request) or None
        request.state.lang = lang

        response = await call_next(request)
        return response


def setup_debugpy():
    debugpy = import_module("debugpy")

    # Start listening for debugger connections
    debugpy.listen(("0.0.0.0", 3000))
    logger.info("🐛 Debugger ready to attach from VS Code! Select 'OL: Attach to FastAPI Container'.")


sentry: Sentry | None = None


def _include_routers(app: FastAPI) -> None:  # noqa: PLR0915 - one import and one include per router
    """Include all FastAPI routers."""
    from openlibrary.fastapi import languages
    from openlibrary.fastapi.about import pages as about_pages
    from openlibrary.fastapi.account import pages as account_pages
    from openlibrary.fastapi.account import router as account_router
    from openlibrary.fastapi.admin import router as admin_router
    from openlibrary.fastapi.authors import pages as authors_pages
    from openlibrary.fastapi.barcodescanner import pages as barcodescanner_pages
    from openlibrary.fastapi.book_identifiers import pages as book_identifiers_pages
    from openlibrary.fastapi.books import router as books_router
    from openlibrary.fastapi.borrow import pages as borrow_pages
    from openlibrary.fastapi.borrow import router as borrow_router
    from openlibrary.fastapi.cdn import router as cdn_router
    from openlibrary.fastapi.checkins import router as checkins_router
    from openlibrary.fastapi.covers import router as covers_router
    from openlibrary.fastapi.data_dumps import router as data_dumps_router
    from openlibrary.fastapi.documents import router as documents_router
    from openlibrary.fastapi.home import pages as home_pages
    from openlibrary.fastapi.importapi import router as importapi_router
    from openlibrary.fastapi.internal.api import router as internal_router
    from openlibrary.fastapi.library_explorer import pages as library_explorer_pages
    from openlibrary.fastapi.link import router as link_router
    from openlibrary.fastapi.list_stats import pages as list_stats_pages
    from openlibrary.fastapi.list_stats import router as list_stats_router
    from openlibrary.fastapi.lists import pages as lists_pages
    from openlibrary.fastapi.lists import router as lists_router
    from openlibrary.fastapi.merge_authors import router as merge_authors_router
    from openlibrary.fastapi.merge_stats import pages as merge_stats_pages
    from openlibrary.fastapi.merges import pages as merges_pages
    from openlibrary.fastapi.merges import router as merges_router
    from openlibrary.fastapi.partials import router as partials_router
    from openlibrary.fastapi.public_my_books import router as public_my_books_router
    from openlibrary.fastapi.publishers import pages as publishers_pages
    from openlibrary.fastapi.publishers import router as publishers_router
    from openlibrary.fastapi.query import router as query_router
    from openlibrary.fastapi.readinglog_stats import pages as readinglog_stats_pages
    from openlibrary.fastapi.readinglog_stats import router as readinglog_stats_router
    from openlibrary.fastapi.recentchanges import pages as recentchanges_pages
    from openlibrary.fastapi.search import pages as search_pages
    from openlibrary.fastapi.search import router as search_router
    from openlibrary.fastapi.show_records import pages as show_records_pages
    from openlibrary.fastapi.snippets import pages as snippets_pages
    from openlibrary.fastapi.snippets import router as snippets_router
    from openlibrary.fastapi.stats import router as stats_router
    from openlibrary.fastapi.status import pages as status_pages
    from openlibrary.fastapi.status import public_router as status_public_router
    from openlibrary.fastapi.status import router as status_router
    from openlibrary.fastapi.subjects import router as subjects_router
    from openlibrary.fastapi.tags import pages as tags_pages
    from openlibrary.fastapi.tasks import pages as tasks_pages
    from openlibrary.fastapi.tasks import public_pages as tasks_public_pages
    from openlibrary.fastapi.tasks import router as tasks_router
    from openlibrary.fastapi.trending import pages as trending_pages
    from openlibrary.fastapi.work_search import pages as work_search_pages
    from openlibrary.fastapi.yearly_reading_goals import (
        router as yearly_reading_goals_router,
    )

    app.include_router(account_router)
    app.include_router(books_router)
    app.include_router(borrow_router)
    app.include_router(cdn_router)
    app.include_router(checkins_router)
    app.include_router(covers_router)
    app.include_router(data_dumps_router)
    app.include_router(documents_router)
    app.include_router(importapi_router)
    app.include_router(internal_router)
    app.include_router(admin_router)
    app.include_router(languages.router)
    app.include_router(link_router)
    app.include_router(list_stats_router)
    app.include_router(lists_router)
    app.include_router(merge_authors_router)
    app.include_router(merges_router)
    app.include_router(partials_router)
    app.include_router(public_my_books_router)
    app.include_router(publishers_router)
    app.include_router(query_router)
    app.include_router(readinglog_stats_router)
    app.include_router(search_router)
    app.include_router(snippets_router)
    app.include_router(stats_router)
    app.include_router(status_public_router)
    app.include_router(status_router)
    app.include_router(subjects_router)
    app.include_router(tasks_router)
    app.include_router(yearly_reading_goals_router)

    # HTML pages, wrapped in the site shell (SitePageRoute).
    app.include_router(about_pages)
    app.include_router(account_pages)
    app.include_router(authors_pages)
    app.include_router(barcodescanner_pages)
    app.include_router(book_identifiers_pages)
    app.include_router(borrow_pages)
    app.include_router(home_pages)
    app.include_router(languages.pages)
    app.include_router(library_explorer_pages)
    app.include_router(list_stats_pages)
    app.include_router(lists_pages)
    app.include_router(merge_stats_pages)
    app.include_router(merges_pages)
    app.include_router(publishers_pages)
    app.include_router(readinglog_stats_pages)
    app.include_router(recentchanges_pages)
    app.include_router(search_pages)
    app.include_router(show_records_pages)
    app.include_router(snippets_pages)
    app.include_router(status_pages)
    app.include_router(tags_pages)
    app.include_router(tasks_pages)
    app.include_router(tasks_public_pages)
    app.include_router(trending_pages)
    app.include_router(work_search_pages)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Lifespan context manager for startup and shutdown events."""
    if get_ol_env().LOCAL_DEV:
        if os.environ.get("OL_DEBUGPY") == "1":
            setup_debugpy()
        else:
            logger.info("Debugger is off. To attach from VS Code, restart with: OL_DEBUGPY=1 docker compose up -d fast_web")
    from openlibrary.core.async_db import close_pool, init_pool

    await init_pool()
    # Here, not in create_app(): gunicorn calls the factory before the worker's loop runs.
    async_cache.configure(get_settings().async_cache_url)
    try:
        async with saturation_metrics.sampling():
            yield
    finally:
        await close_pool()


def create_app() -> FastAPI:
    install_connection_recovery()
    if "pytest" not in sys.modules:
        _setup_env()

        if os.environ.get("CI"):
            import pytest

            pytest.skip("Skipping in CI", allow_module_level=True)

        try:
            # We still call this even though we don't use it because of the side effects
            _load_legacy_wsgi()

            global sentry
            if sentry is None:
                sentry = init_sentry(getattr(infogami.config, "sentry", {}))
                # Temporary, to compare the frameworks during the migration. Once web.py is gone, drop the
                # `fastapi` and `framework` tags here and webpy_framework_tag_processor in openlibrary/utils/sentry.py.
                set_tag("fastapi", True)
                set_tag("framework", "fastapi")

        except Exception:
            logger.exception("Failed to initialize legacy WSGI app")
            raise

    app = FastAPI(
        title="Open Library API",
        description=(
            "The Open Library API provides comprehensive access to library catalog data including "
            "books, authors, works, lists, and user data. Supports both public and authenticated "
            "endpoints with full data validation and type safety."
        ),
        version="1.0.0",
        contact={"name": "Open Library Team", "url": "https://openlibrary.org", "email": "openlibrary@archive.org"},
        license_info={"name": "AGPL-3.0", "url": "https://github.com/internetarchive/openlibrary/blob/master/LICENSE"},
        debug=get_ol_env().LOCAL_DEV,
        lifespan=lifespan,
        strict_content_type=False,  # A breaking change and not applicable to our app. See: https://fastapi.tiangolo.com/advanced/strict-content-type/
    )

    app.add_exception_handler(SolrUnavailableError, solr_unavailable_handler)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],  # Allows all origins
        allow_credentials=False,  # We don't want to allow cookies because then we have to limit origins.
        allow_methods=["GET", "HEAD", "OPTIONS"],
        allow_headers=["Range"],
        expose_headers=["Accept-Ranges", "Content-Range", "ETag"],
        max_age=3600 * 24,  # Cache preflight response for 24 hours
        # Keep in sync with
        # https://github.com/internetarchive/openlibrary/blob/1606a0d27d16f1fe64991884002a86d3597d9ecb/openlibrary/plugins/openlibrary/processors.py#L70-L89
    )
    # Added after CORSMiddleware so that it wraps it, and its headers win.
    app.add_middleware(TrendingCORSMiddleware)

    # Needed for the staging nginx proxy
    app.add_middleware(ProxyHeadersMiddleware, trusted_hosts="*")

    app.add_middleware(ABTestingMiddleware)

    @app.middleware("http")
    async def add_fastapi_header(request: Request, call_next):
        """Middleware to add a header indicating the response came from FastAPI."""
        response = await call_next(request)
        if "X-Served-By" not in response.headers:
            response.headers["X-Served-By"] = "FastAPI"
        return response

    @app.middleware("http")
    async def add_content_security_policy(request: Request, call_next):
        """Sends the report-only policy in openlibrary/utils/csp.py; pages proxied from web.py already carry it."""
        response = await call_next(request)
        response.headers.setdefault(csp.HEADER, csp.POLICY)
        return response

    # Add prometheus metrics. web.py records the same ones; see openlibrary/utils/prometheus.py
    Instrumentator(
        should_group_status_codes=False,
        excluded_handlers=list(prometheus.EXCLUDED_HANDLERS),
    ).add(prometheus.request_metrics("fastapi")).instrument(app)
    prometheus_multiprocess.expose(app)
    app.add_middleware(saturation_metrics.InFlightMiddleware)

    @app.middleware("http")
    async def set_context(request: Request, call_next):
        set_context_from_fastapi(request)
        response = await call_next(request)
        return response

    # setup_i18n is below set_context so that it can use the request.state.lang in set_context
    # because the handlers are called in reverse order
    setup_i18n(app)

    # Outermost, so `total` covers the other middleware and crashes' 500 pages get the header. Off with `server_timing: false`.
    if infogami.config.get("server_timing", True):
        server_timing.install_legacy_bridge()
        add_server_timing(app)

    # Before the /static mount, which would otherwise answer /static/sitemaps/.
    from openlibrary.fastapi.bucket_files import router as bucket_files_router

    app.include_router(bucket_files_router)

    # Serve static assets directly from the project static directory.
    # This mirrors legacy /static/* behavior while we migrate endpoints to FastAPI.
    app.mount("/static", StaticFiles(directory=STATIC_ROOT), name="static")

    # --- Fast routes (mounted within this app) ---
    # async: a sync handler runs in the threadpool, so the readiness probe
    # would queue behind slow sync handlers when the pool is busy.
    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    _include_routers(app)

    # FastAPI is the front door for local dev and testing; proxy the rest to
    # web.py (production keeps web.py on :8080, so the proxy stays off). Outside
    # local dev, serve only the real testing and staging hosts.
    if get_ol_env().LOCAL_DEV or get_deployment_name() == "testing":

        @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"])
        async def fallback(request: Request, path: str) -> Response:
            host = request.headers.get("host", "").split(":")[0]
            if not get_ol_env().LOCAL_DEV and host not in ("testing.openlibrary.org", "staging.openlibrary.org"):
                raise HTTPException(status_code=404)
            if request.headers.get("X-Proxied-By") == "FastAPI":
                raise HTTPException(status_code=404)
            if get_ol_env().WEBPY_IN_PROCESS:
                return await webpy_in_process.serve_webpy(request)
            return await proxy.proxy_to_webpy(request)

    return app


# Use factory: ``uvicorn --factory openlibrary.asgi_app:create_app``
# (keeps reloader parent light, per https://uvicorn.dev/#application-factories
# For gunicorn prod, use ``openlibrary.asgi_app:create_app()`` (call via
# gunicorn.util.import_app).
