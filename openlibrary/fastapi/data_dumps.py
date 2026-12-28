"""The ``/data/*.txt.gz`` links, which redirect to the data dumps on archive.org."""

import datetime as dt
from typing import Literal

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import RedirectResponse

from openlibrary.core import async_cache
from openlibrary.core.ia import IA_BASE_URL, get_async_session
from openlibrary.fastapi.shared.nonblocking import nonblocking

router = APIRouter()

# Should include openlibrary/data/dump.py split_dump's types at least
type DumpType = Literal[
    "authors",
    "covers_metadata",
    "editions",
    "works",
    "redirects",
    "deletes",
    "lists",
    "other",
    "deworks",
    "ratings",
    "reading-log",
    "wikidata",
]
type DumpDate = dt.date | Literal["latest"]


@async_cache.cache.early(ttl="30d", early_ttl="30m")
async def get_ol_dumps() -> list[str]:
    """All archive.org items in the ol_exports collection uploaded by archive.org staff."""
    url = IA_BASE_URL + "/advancedsearch.php?q=collection:ol_exports+AND+(ol_dump+OR+ol_cdump)&fl[]=identifier&output=json&rows=1000"
    response = await get_async_session().get(url, timeout=30, follow_redirects=True, extensions={"server_timing": "ia-search"})
    response.raise_for_status()
    docs = response.json()["response"]["docs"]
    return sorted(doc["identifier"] for doc in docs)


async def _redirect_to_dump(kind: Literal["ol_dump", "ol_cdump"], date: DumpDate, dump_type: DumpType | None = None) -> RedirectResponse:
    items = [item for item in await get_ol_dumps() if item.startswith(kind)]
    if date != "latest":
        items = [item for item in items if item == f"{kind}_{date}"]
    if not items:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    item = items[-1]
    filename = f"{kind}_{dump_type}{item.removeprefix(kind)}" if dump_type else item
    return RedirectResponse(f"{IA_BASE_URL}/download/{item}/{filename}.txt.gz", status_code=status.HTTP_302_FOUND)


# Must come before ol_dump, whose path matches these URLs too.
@nonblocking
@router.api_route("/data/ol_dump_{dump_type}_{date}.txt.gz", methods=["GET", "HEAD"], include_in_schema=False)
async def ol_dump_of_type(dump_type: DumpType, date: DumpDate) -> RedirectResponse:
    return await _redirect_to_dump("ol_dump", date, dump_type)


@nonblocking
@router.api_route("/data/ol_dump_{date}.txt.gz", methods=["GET", "HEAD"], include_in_schema=False)
async def ol_dump(date: DumpDate) -> RedirectResponse:
    return await _redirect_to_dump("ol_dump", date)


@nonblocking
@router.api_route("/data/ol_cdump_{date}.txt.gz", methods=["GET", "HEAD"], include_in_schema=False)
async def ol_cdump(date: DumpDate) -> RedirectResponse:
    return await _redirect_to_dump("ol_cdump", date)
