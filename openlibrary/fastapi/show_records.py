"""`/show-records/...`: the source record (usually MARC) an edition was imported from.

Every page here reads its record straight from archive.org, which serves a file
through a redirect to a storage node and a byte range into it. Those reads are
slow and sometimes fail, so a timeout, a connection failure or an HTTP error is
shown as a one-line "ERROR: ..." page rather than a 500.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Query, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse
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

# Read the record's own length, not a fixed 100 KB window: archive.org has to seek
# and stream every byte from a storage node. The length comes from the URL, so cap
# it, and read at least the leader, whose first five bytes carry the real length.
# The five bytes after the record are the next record's length, for the "Next" link.
MAX_RECORD_BYTES = 100_000
MIN_RECORD_BYTES = 5
NEXT_LENGTH_BYTES = 5

# archive.org usually answers in well under a second but has taken 4-5s when degraded (#13874).
# Waiting here doesn't hold a worker, and the page is useless without the record.
TIMEOUT = 10.0

# https://openlibrary.org/show-records/marc_western_washington_univ/wwu_bibs.mrc_revrev.mrc:299505697:862
re_bad_meta_mrc = re.compile(r"^([^/]+)_meta\.mrc$")


def archive_org_error(response: httpx.Response) -> str:
    """archive.org's answer as the one-line "ERROR:…" page these URLs answer with."""
    kind = "Server" if response.status_code >= 500 else "Client"
    return f"ERROR:{response.status_code} {kind} Error: {response.reason_phrase} for url: {response.url}"


async def fetch_bytes(url: str, headers: dict[str, str] | None = None) -> bytes:
    """GET an archive.org URL, following its redirect to a storage node."""
    response = await get_async_session().get(url, headers=headers, timeout=TIMEOUT, follow_redirects=True)
    response.raise_for_status()
    return response.content


def get_edition(key: str):
    """The edition a record was imported into, for the breadcrumb."""
    return site.get().get(key)


async def breadcrumb_edition(books: list[str]):
    if not books:
        return None
    return await run_in_threadpool(get_edition, books[0])


@pages.get("/show-marc/{param:path}")
async def show_marc_redirect(param: str) -> RedirectResponse:
    """What /show-marc/ was called before these pages moved here."""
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
    except httpx.TimeoutException:
        return SitePage("ERROR: archive.org timed out")
    except httpx.TransportError:
        return SitePage("ERROR: could not reach archive.org")
    except httpx.HTTPStatusError as e:
        return SitePage(archive_org_error(e.response))

    if (len_in_rec := int(result[:5])) != length:
        return RedirectResponse(f"/show-records/{filename}:{offset}:{len_in_rec}", status_code=status.HTTP_303_SEE_OTHER)

    following = result[length : length + NEXT_LENGTH_BYTES]
    next_length = int(following) if len(following) == NEXT_LENGTH_BYTES and following.isdigit() else None

    if format == "raw":
        return Response(result[0:length], media_type="application/marc")

    try:
        record = html.html_record(result[0:length])
    except ValueError, PymarcException:
        record = None

    source_record = get_source_record(f"{filename}:{offset}:{length}")
    title = "MARC Record from " + source_record.source_name
    body = render_jinja_template(
        "showmarc.html.jinja",
        record=record,
        filename=filename,
        begin=offset,
        length=length,
        edition=await breadcrumb_edition(books),
        source_record=source_record,
        show_next=bool(user and user.is_super_librarian and next_length),
        next_length=next_length,
        title=title,
    )
    return SitePage(body, page=PageMeta(title=title))


@pages.get("/show-records/ia:{ia}")
async def show_ia(ia: str) -> Response:
    try:
        data = await fetch_bytes(f"https://archive.org/download/{ia}/{ia}_meta.mrc")
    except httpx.TimeoutException:
        return SitePage("ERROR: archive.org timed out")
    except httpx.TransportError:
        return SitePage("ERROR: could not reach archive.org")
    except httpx.HTTPStatusError as e:
        if e.response.status_code != status.HTTP_404_NOT_FOUND:
            return SitePage(archive_org_error(e.response))
        return await show_item(ia)

    books = await infobase_async.things({"type": "/type/edition", "source_records": "ia:" + ia}) or await infobase_async.things(
        {"type": "/type/edition", "ocaid": ia}
    )

    try:
        leader_len = int(data[:5])
    except ValueError:
        return SitePage("ERROR reading MARC for " + ia)

    if len(data) != leader_len:
        data = data.decode("utf-8").encode("raw_unicode_escape")
    assert len(data) == int(data[:5])

    try:
        record = html.html_record(data)
    except ValueError, PymarcException:
        record = None

    title = "MARC record from Internet Archive"
    body = render_jinja_template("showia.html.jinja", ia=ia, record=record, edition=await breadcrumb_edition(books), title=title)
    return SitePage(body, page=PageMeta(title=title))


async def show_item(ia: str) -> Response:
    """An item with no MARC record of its own: send the reader to archive.org, or show why not."""
    try:
        await fetch_bytes(f"https://archive.org/download/{ia}/{ia}_meta.xml")
    except httpx.TimeoutException:
        return SitePage("ERROR: archive.org timed out")
    except httpx.TransportError:
        return SitePage("ERROR: could not reach archive.org")
    except httpx.HTTPStatusError as e:
        return SitePage(archive_org_error(e.response))
    return RedirectResponse("https://archive.org/details/" + ia, status_code=status.HTTP_303_SEE_OTHER)


@pages.get("/show-records/amazon:{asin}")
async def show_amazon(asin: str) -> SitePage:
    title = _("Record details of") + " amazon:" + asin
    return SitePage(render_jinja_template("showamazon.html.jinja", asin=asin, title=title), page=PageMeta(title=title))


@pages.get("/show-records/bwb:{isbn}")
async def show_bwb(isbn: str) -> SitePage:
    title = _("Record details of") + " bwb:" + isbn
    return SitePage(render_jinja_template("showbwb.html.jinja", isbn=isbn, title=title), page=PageMeta(title=title))


@pages.get("/show-records/google_books:{isbn}")
async def show_google_books(isbn: str) -> SitePage:
    title = _("Record details of") + " google_books:" + isbn
    return SitePage(render_jinja_template("showgoogle_books.html.jinja", isbn=isbn, title=title), page=PageMeta(title=title))
