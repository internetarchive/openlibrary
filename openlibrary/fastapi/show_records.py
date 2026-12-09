"""`/show-records/...`: the source record an edition was imported from.

MARC and `ia:` records are read from archive.org on each request. Those reads are
slow and sometimes fail, so a failed read shows a one-line "ERROR: ..." page, not a 500.
Open Library keeps no copy of bookseller or Google Books records, so their pages link out.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal, NamedTuple

import httpx
from fastapi import APIRouter, Query, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse
from markupsafe import escape
from pymarc.exceptions import PymarcException

from openlibrary.catalog.marc import html
from openlibrary.core import infobase_async
from openlibrary.core.ia import get_async_session
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.core.source_records import get_source_record
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.utils.request_context import site

pages = APIRouter(route_class=SitePageRoute)

# Read only the record, not a fixed 100 KB window. The length comes from the URL and
# may be wrong, so cap it, and read at least the first five bytes, which hold the real
# length. The five bytes after the record hold the next record's length, for "Next".
MAX_RECORD_BYTES = 100_000
MIN_RECORD_BYTES = 5
NEXT_LENGTH_BYTES = 5

# archive.org usually answers in well under a second but has taken 4-5s when slow.
# Waiting doesn't hold a worker here, and the page is useless without the record.
TIMEOUT = 10.0

# An item's own MARC file, e.g. isbn_9781555531799_meta.mrc, is shown at /show-records/ia:<item>.
re_bad_meta_mrc = re.compile(r"^([^/]+)_meta\.mrc$")


def archive_org_error(error: httpx.HTTPError) -> SitePage:
    """The one-line "ERROR: ..." page for a failed archive.org read."""
    if isinstance(error, httpx.TimeoutException):
        return SitePage("ERROR: archive.org timed out")
    if isinstance(error, httpx.HTTPStatusError):
        response = error.response
        kind = "Server" if response.status_code >= 500 else "Client"
        return SitePage(escape(f"ERROR:{response.status_code} {kind} Error: {response.reason_phrase} for url: {response.url}"))
    return SitePage("ERROR: could not reach archive.org")


async def fetch_bytes(url: str, headers: dict[str, str] | None = None) -> bytes:
    """GET an archive.org URL, following its redirect to a storage node."""
    response = await get_async_session().get(url, headers=headers, timeout=TIMEOUT, follow_redirects=True, extensions={"server_timing": "ia-download"})
    response.raise_for_status()
    return response.content


def get_edition(key: str):
    """The edition a record was imported into, for the breadcrumb."""
    return site.get().get(key)


async def breadcrumb_edition(books: list[str]):
    if not books:
        return None
    return await run_in_threadpool(get_edition, books[0])


class MetaRow(NamedTuple):
    """A row of the record details table. ``text`` is a link when ``href`` is set."""

    label: str
    text: str
    href: str | None = None


async def marc_record_page(data: bytes, title: str, rows: list[MetaRow], books: list[str], next_url: str | None = None) -> SitePage:
    try:
        record = html.html_record(data)
    except ValueError, PymarcException:
        record = None
    body = render_jinja_template(
        "showmarc.html.jinja",
        record=record,
        rows=rows,
        edition=await breadcrumb_edition(books),
        next_url=next_url,
        title=title,
    )
    return SitePage(body, page=PageMeta(title=title))


@pages.get("/show-marc/{param:path}")
async def show_marc_redirect(param: str) -> RedirectResponse:
    """/show-marc/ is the old name for /show-records/."""
    return RedirectResponse("/show-records/" + param, status_code=status.HTTP_303_SEE_OTHER)


@pages.get("/show-records/{filename:path}:{offset:int}:{length:int}")
async def show_marc(
    filename: str,
    offset: int,
    length: int,
    user: CurrentUserDep,
    format: Annotated[Literal["raw"] | None, Query()] = None,
) -> Response:
    if m := re_bad_meta_mrc.match(filename):
        return RedirectResponse("/show-records/ia:" + m.group(1), status_code=status.HTTP_303_SEE_OTHER)

    books = await infobase_async.things({"type": "/type/edition", "source_records": f"marc:{filename}:{offset}:{length}"})

    try:
        size = min(max(length, MIN_RECORD_BYTES), MAX_RECORD_BYTES)
        result = await fetch_bytes(
            "https://archive.org/download/" + filename,
            {"Range": f"bytes={offset}-{offset + size + NEXT_LENGTH_BYTES - 1}"},
        )
    except httpx.HTTPError as e:
        return archive_org_error(e)

    try:
        len_in_rec = int(result[:5])
    except ValueError:
        return SitePage(escape("ERROR reading MARC for " + filename))
    if len_in_rec != length:
        return RedirectResponse(f"/show-records/{filename}:{offset}:{len_in_rec}", status_code=status.HTTP_303_SEE_OTHER)

    following = result[length : length + NEXT_LENGTH_BYTES]
    next_length = int(following) if len(following) == NEXT_LENGTH_BYTES and following.isdigit() else None

    if format == "raw":
        return Response(result[0:length], media_type="application/marc")

    source_record = get_source_record(f"{filename}:{offset}:{length}")
    raw_url = source_record.url + "?format=raw"
    rows = [
        MetaRow(_("Record ID"), source_record.id),
        MetaRow(_("Source"), source_record.source_name, source_record.source_url),
        MetaRow(_("Download Link"), raw_url, raw_url),
    ]
    next_url = f"../{filename}:{offset + length}:{next_length}" if user and user.is_super_librarian and next_length else None
    return await marc_record_page(result[0:length], "MARC Record from " + source_record.source_name, rows, books, next_url)


@pages.get("/show-records/ia:{ia}")
async def show_ia(ia: str) -> Response:
    try:
        data = await fetch_bytes(f"https://archive.org/download/{ia}/{ia}_meta.mrc")
    except httpx.HTTPError as e:
        if isinstance(e, httpx.HTTPStatusError) and e.response.status_code == status.HTTP_404_NOT_FOUND:
            return await show_item(ia)
        return archive_org_error(e)

    books = await infobase_async.things({"type": "/type/edition", "source_records": "ia:" + ia}) or await infobase_async.things(
        {"type": "/type/edition", "ocaid": ia}
    )

    try:
        leader_len = int(data[:5])
    except ValueError:
        return SitePage(escape("ERROR reading MARC for " + ia))

    if len(data) != leader_len:
        data = data.decode("utf-8").encode("raw_unicode_escape")
    assert len(data) == int(data[:5])

    download = f"https://archive.org/download/{ia}/{ia}"
    rows = [
        MetaRow(_("Record ID"), "ia:" + ia),
        MetaRow(_("Source"), _("Internet Archive"), "//archive.org/details/" + ia),
        MetaRow(_("Download MARC XML"), download + "_marc.xml", download + "_marc.xml"),
        MetaRow(_("Download MARC binary"), f"https://www.archive.org/download/{ia}/{ia}_meta.mrc", download + "_meta.mrc"),
    ]
    return await marc_record_page(data, "MARC record from Internet Archive", rows, books)


async def show_item(ia: str) -> Response:
    """Send an item with no MARC file to its archive.org page, or show why it can't be read."""
    try:
        await fetch_bytes(f"https://archive.org/download/{ia}/{ia}_meta.xml")
    except httpx.HTTPError as e:
        return archive_org_error(e)
    return RedirectResponse("https://archive.org/details/" + ia, status_code=status.HTTP_303_SEE_OTHER)


def external_record_page(record_id: str, url: str) -> SitePage:
    """The page for a bookseller or Google Books record, which links to their copy at ``url``."""
    title = _("Record details of") + " " + record_id
    return SitePage(render_jinja_template("showexternal.html.jinja", url=url, title=title), page=PageMeta(title=title))


@pages.get("/show-records/amazon:{asin}")
async def show_amazon(asin: str) -> SitePage:
    return external_record_page("amazon:" + asin, "https://www.amazon.com/gp/product/" + asin)


@pages.get("/show-records/bwb:{isbn}")
async def show_bwb(isbn: str) -> SitePage:
    return external_record_page("bwb:" + isbn, "https://www.betterworldbooks.com/product/detail/" + isbn)


@pages.get("/show-records/google_books:{isbn}")
async def show_google_books(isbn: str) -> SitePage:
    return external_record_page("google_books:" + isbn, "https://www.googleapis.com/books/v1/volumes?q=isbn:" + isbn)
