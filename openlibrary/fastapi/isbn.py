"""The `/isbn` and `/ISBN` redirect routes."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse

from infogami.utils.app import media_types, parse_accept
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.models import Edition
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.site_page import SitePage, SitePageRoute, get_shell_user_sync
from openlibrary.i18n import gettext as _
from openlibrary.utils.isbn import canonical, remove_high_priority
from openlibrary.utils.request_context import site

logger = logging.getLogger(__name__)

pages = APIRouter(route_class=SitePageRoute)

#: Encodings infogami recognizes as path suffixes, preserved by web.py's isbn_lookup on redirect.
ENCODINGS = ("json", "rdf", "opds", "marcxml", "yml")

#: web.py's isbn_lookup matched only paths with at least 10 characters (an ISBN-10 or an ASIN).
MIN_ISBN_LENGTH = 10


def _redirect_encoding(request: Request) -> str | None:
    """Match infogami's find_encoding(): Accept wins on GET, Content-Type on other methods, else the path suffix."""
    if request.method == "GET":
        if (accept := request.headers.get("accept")) and (encoding := media_types.get(parse_accept(accept)[0]["media_type"])):
            return encoding
    elif (content_type := request.headers.get("content-type")) and (encoding := media_types.get(content_type)):
        return encoding
    for encoding in ENCODINGS:
        if request.url.path.endswith("." + encoding):
            return encoding
    return None


def _page_list(path: str) -> list:
    """Pages under a /templates or /macros path, as PageList.html.jinja expects."""
    current_site = site.get()
    query = {
        "key~": path + "/*",
        "a:type!=": "/type/delete",
        "b:type!=": "/type/redirect",
        "sort": "key",
        "limit": 500,
    }
    return [current_site.get(key, lazy=True) for key in current_site.things(query)]


def _not_found(request: Request, *, create: bool) -> Response:
    path = request.url.path
    pages = _page_list(path) if "/templates" in path or "/macros" in path else None
    # Only the create link reads the user, so a plain missing ISBN costs no lookup.
    user = get_shell_user_sync(request) if create else None
    body = render_jinja_template("notfound.html.jinja", path=path, create=create, user=user, pages=pages)
    return SitePage(body, page=PageMeta(title=_("%(path)s is not found", path=path)), status_code=status.HTTP_404_NOT_FOUND)


def _lookup(request: Request, isbn: str) -> Response:
    # Strip the suffix before canonicalizing, even when the chosen encoding came from a header.
    for encoding in ENCODINGS:
        if isbn.endswith("." + encoding):
            isbn = isbn[: -len(encoding) - 1]
            break

    if len(isbn) < MIN_ISBN_LENGTH:
        # Shorter paths fell through to web.py's generic 404, which offers the create link to admins.
        return _not_found(request, create=True)

    ext = ""
    if (redirect_encoding := _redirect_encoding(request)) and request.url.path.endswith("." + redirect_encoding):
        ext = "." + redirect_encoding

    if not isbn.upper().startswith("B"):
        isbn = canonical(isbn)

    high_priority = request.query_params.get("high_priority") == "true"
    query = request.url.query
    if "high_priority" in query:
        query = remove_high_priority(query)
    if query:
        ext += "?" + query

    try:
        if ed := Edition.from_isbn(isbn_or_asin=isbn, high_priority=high_priority, allow_import=False):
            return RedirectResponse(ed.key + ext, status_code=status.HTTP_302_FOUND)
    except Exception as e:  # noqa: BLE001 - match the web.py handler's error response
        logger.error(e)
        return HTMLResponse(repr(e))

    return _not_found(request, create=False)


@pages.get("/isbn/{isbn:path}")
def isbn(request: Request, isbn: str) -> Response:
    return _lookup(request, isbn)


@pages.get("/ISBN/{isbn:path}")
def isbn_upper(request: Request, isbn: str) -> Response:
    return _lookup(request, isbn)
