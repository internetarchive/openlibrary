"""The `/isbn` and `/ISBN` redirect routes."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request, Response, status
from fastapi.responses import PlainTextResponse, RedirectResponse

from openlibrary import accounts
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.models import Edition
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.site_page import SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.utils.isbn import canonical, remove_high_priority

logger = logging.getLogger(__name__)

pages = APIRouter(route_class=SitePageRoute)


def _lookup(request: Request, isbn: str, *, json_suffix: bool) -> Response:
    if not isbn.upper().startswith("B"):
        isbn = canonical(isbn)

    high_priority = request.query_params.get("high_priority") == "true"
    ext = ".json" if json_suffix else ""
    if query := remove_high_priority(request.url.query):
        ext += "?" + query

    try:
        if ed := Edition.from_isbn(isbn_or_asin=isbn, high_priority=high_priority, allow_import=False):
            return RedirectResponse(ed.key + ext, status_code=status.HTTP_302_FOUND)
    except Exception as e:  # noqa: BLE001 - match the web.py handler's error response
        logger.error(e)
        return PlainTextResponse(repr(e))

    path = request.url.path
    body = render_jinja_template("notfound.html.jinja", path=path, create=False, user=accounts.get_current_user(), page_list_html="")
    return SitePage(body, page=PageMeta(title=_("%(path)s is not found", path=path)), status_code=status.HTTP_404_NOT_FOUND)


@pages.get("/isbn/{isbn:path}.json")
def isbn_json(request: Request, isbn: str) -> Response:
    return _lookup(request, isbn, json_suffix=True)


@pages.get("/isbn/{isbn:path}")
def isbn(request: Request, isbn: str) -> Response:
    return _lookup(request, isbn, json_suffix=False)


@pages.get("/ISBN/{isbn:path}.json")
def isbn_upper_json(request: Request, isbn: str) -> Response:
    return _lookup(request, isbn, json_suffix=True)


@pages.get("/ISBN/{isbn:path}")
def isbn_upper(request: Request, isbn: str) -> Response:
    return _lookup(request, isbn, json_suffix=False)
