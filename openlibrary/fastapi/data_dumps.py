"""The ``/data/*.txt.gz`` links, which redirect to the data dumps on archive.org."""

import re

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import RedirectResponse

from openlibrary.core import async_cache
from openlibrary.core.ia import IA_BASE_URL, get_async_session
from openlibrary.fastapi.shared.nonblocking import nonblocking

router = APIRouter()

# Should include openlibrary/data/dump.py split_dump's types at least
DUMP_TYPES = (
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
)

DUMP_VERSION = re.compile(rf"(?:(?P<dump_type>{'|'.join(DUMP_TYPES)})_)?(?P<edition>latest|\d{{4}}-\d{{2}}-\d{{2}})", re.ASCII)


@async_cache.cache.early(ttl="30d", early_ttl="30m")
async def get_ol_dumps() -> list[str]:
    """All archive.org items in the ol_exports collection uploaded by archive.org staff."""
    url = IA_BASE_URL + "/advancedsearch.php?q=collection:ol_exports+AND+(ol_dump+OR+ol_cdump)&fl[]=identifier&output=json&rows=1000"
    response = await get_async_session().get(url, timeout=30, follow_redirects=True, extensions={"server_timing": "ia-search"})
    response.raise_for_status()
    docs = response.json()["response"]["docs"]
    return sorted(doc["identifier"] for doc in docs)


async def _redirect_to_dump(kind: str, version: str) -> RedirectResponse:
    """``kind`` is "ol_dump" or "ol_cdump", and ``version`` is like "latest", "2026-11-30" or "works_latest"."""
    match = DUMP_VERSION.fullmatch(version)
    # Only ol_dump is split by type.
    if not match or (match["dump_type"] and kind == "ol_cdump"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    items = [item for item in await get_ol_dumps() if item.startswith(kind)]
    if match["edition"] != "latest":
        items = [item for item in items if item == f"{kind}_{match['edition']}"]
    if not items:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    item = items[-1]
    filename = f"{kind}_{match['dump_type']}{item.removeprefix(kind)}" if match["dump_type"] else item
    return RedirectResponse(f"{IA_BASE_URL}/download/{item}/{filename}.txt.gz", status_code=status.HTTP_302_FOUND)


@nonblocking
@router.api_route("/data/ol_dump_{version}.txt.gz", methods=["GET", "HEAD"], include_in_schema=False)
async def ol_dump(version: str) -> RedirectResponse:
    return await _redirect_to_dump("ol_dump", version)


@nonblocking
@router.api_route("/data/ol_cdump_{version}.txt.gz", methods=["GET", "HEAD"], include_in_schema=False)
async def ol_cdump(version: str) -> RedirectResponse:
    return await _redirect_to_dump("ol_cdump", version)
