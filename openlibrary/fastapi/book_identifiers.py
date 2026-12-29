"""`/ia/{key}` and `/oclc/{key}`: redirect edition identifiers to their book pages."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.site_page import SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.utils.request_context import site

logger = logging.getLogger(__name__)

pages = APIRouter(route_class=SitePageRoute)

ENCODINGS = ("json", "yml", "rdf", "opds", "marcxml")


def _resolve(provider: str, raw_key: str, query: str) -> str | None:
    field = "oclc_numbers" if provider.lower() == "oclc" else "ocaid"
    value = raw_key
    ext = ""
    for encoding in ENCODINGS:
        suffix = f".{encoding}"
        if value.endswith(suffix):
            value = value[: -len(suffix)]
            ext = suffix
            break
    if query:
        ext += f"?{query}"
    if field == "oclc_numbers":
        value = value.replace("_", " ")

    result = site.get().things({"type": "/type/edition", field: value})
    if result:
        return result[0] + ext
    if field != "ocaid":
        return None

    alternatives = [
        {"type": "/type/edition", "source_records": f"ia:{value}"},
        {"type": "/type/volume", "ia_id": value},
    ]
    for candidate in alternatives:
        result = site.get().things(candidate)
        if result:
            return result[0] + ext

    from openlibrary import accounts  # noqa: PLC0415
    from openlibrary.plugins.importapi.code import BookImportError, ia_importapi  # noqa: PLC0415

    with accounts.RunAs("ImportBot"):
        try:
            ia_importapi.ia_import(value, require_marc=True)
        except BookImportError:
            logger.exception("Unable to import ia record")
    return f"/books/ia:{value}{ext}"


def _handle(provider: str, key: str, request: Request) -> Any:
    if target := _resolve(provider, key, request.url.query):
        return RedirectResponse(target, status_code=302)
    path = request.url.path
    body = render_jinja_template("notfound.html.jinja", path=path)
    return SitePage(body, page=PageMeta(title=_("%(path)s is not found", path=path)), status_code=404)


@pages.get("/oclc/{key}")
def oclc_book(key: str, request: Request) -> Any:
    return _handle("oclc", key, request)


@pages.get("/ia/{key}")
def ia_book(key: str, request: Request) -> Any:
    return _handle("ia", key, request)


@pages.get("/OCLC/{key}")
def oclc_book_upper(key: str, request: Request) -> Any:
    return _handle("oclc", key, request)


@pages.get("/IA/{key}")
def ia_book_upper(key: str, request: Request) -> Any:
    return _handle("ia", key, request)
