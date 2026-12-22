"""APIs for the experimental book page mockup (static/mockups/), which otherwise reads openlibrary.org directly."""

from __future__ import annotations

import asyncio
import os
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import BaseModel, Field

from infogami import config
from openlibrary.core import cache
from openlibrary.fastapi.auth import require_librarian

PROD = "https://openlibrary.org"
# Seconds to wait on a Tocky job per request; the client asks again while it's still running
TOCKY_WAIT = 25

router = APIRouter()


def count_toc_entries(toc: list) -> tuple[int, int, int]:
    """How rich a table of contents is: its non-empty entries, then those with a description, then with a page number."""
    entries = [e for e in toc if (e.strip() if isinstance(e, str) else isinstance(e, dict) and any(e.get(f) for f in ("label", "title", "value", "pagenum")))]
    if len(entries) == 1:
        # A lone MARC-style contents note, "A -- B -- C", which the page splits into entries
        text = entries[0] if isinstance(entries[0], str) else entries[0].get("title") or ""
        if isinstance(text, str) and " -- " in text:
            return (len(text.split(" -- ")), 0, 0)
    return (
        len(entries),
        sum(1 for e in entries if isinstance(e, dict) and e.get("description")),
        sum(1 for e in entries if isinstance(e, dict) and e.get("pagenum")),
    )


@cache.memoize(key="mockup.edition_texts.v2", expires=24 * 60 * 60)
async def fetch_prod_edition_texts(work_olid: str) -> list[dict]:
    """The editions of a work on openlibrary.org (of its first 5000) that have a description or a table of contents."""
    found: list[dict] = []
    url: str | None = f"{PROD}/works/{work_olid}/editions.json?limit=1000"
    async with httpx.AsyncClient(timeout=30) as client:
        for _ in range(5):
            if not url:
                break
            r = await client.get(url)
            r.raise_for_status()
            data = r.json()
            for e in data.get("entries", []):
                desc = e.get("description")
                text = (desc.get("value", "") if isinstance(desc, dict) else desc or "").strip()
                toc = e.get("table_of_contents") or []
                if text or count_toc_entries(toc)[0]:
                    found.append(
                        {
                            "key": e["key"],
                            "languages": [lang["key"] for lang in e.get("languages", [])],
                            "publish_date": e.get("publish_date"),
                            "publishers": e.get("publishers"),
                            "ocaid": e.get("ocaid"),
                            "description": text,
                            "table_of_contents": toc,
                        }
                    )
            next_path = data.get("links", {}).get("next")
            url = f"{PROD}{next_path}" if next_path else None
    return found


async def fetch_borrowable_editions(work_olid: str, language: list[str] | None) -> list[dict]:
    """Editions with a description or table of contents that can lend them to an edition in one of the languages.
    Editions listing several languages are skipped: they are often bilingual, with text in either language."""
    return [e for e in await fetch_prod_edition_texts(work_olid) if len(e["languages"]) <= 1 and (not language or set(e["languages"]) & set(language))]


@router.get("/mockup/api/description/{work_olid}", include_in_schema=False)
async def longest_edition_description(
    response: Response,
    work_olid: Annotated[str, Path(pattern=r"^OL\d+W$")],
    language: Annotated[list[str] | None, Query(description="Language keys, e.g. /languages/eng; any language if none")] = None,
) -> dict | None:
    """The longest description on an edition of a work on openlibrary.org, among single-language editions in
    one of the languages."""
    response.headers["Cache-Control"] = "public, max-age=3600"
    candidates = [e for e in await fetch_borrowable_editions(work_olid, language) if e["description"]]
    best = max(candidates, key=lambda e: len(e["description"]), default=None)
    return best and {k: v for k, v in best.items() if k != "table_of_contents"}


@router.get("/mockup/api/toc/{work_olid}", include_in_schema=False)
async def richest_edition_toc(
    response: Response,
    work_olid: Annotated[str, Path(pattern=r"^OL\d+W$")],
    language: Annotated[list[str] | None, Query(description="Language keys, e.g. /languages/eng; any language if none")] = None,
) -> dict | None:
    """The richest table of contents on an edition of a work on openlibrary.org (most entries, then most with
    descriptions, then with page numbers), among single-language editions in one of the languages."""
    response.headers["Cache-Control"] = "public, max-age=3600"
    candidates = [e for e in await fetch_borrowable_editions(work_olid, language) if count_toc_entries(e["table_of_contents"])[0] > 1]
    best = max(candidates, key=lambda e: count_toc_entries(e["table_of_contents"]), default=None)
    return best and {k: v for k, v in best.items() if k != "description"}


@cache.memoize(key=lambda client, q: cache.build_cache_key("mockup.work_count", q), expires=24 * 60 * 60)
async def count_prod_works(client: httpx.AsyncClient, q: str) -> int:
    """How many works match a search query on openlibrary.org."""
    r = await client.get(f"{PROD}/search.json", params={"q": q, "limit": 0, "fields": "key"})
    r.raise_for_status()
    return r.json()["numFound"]


class CountsRequest(BaseModel):
    queries: list[str] = Field(max_length=300)


@router.post("/mockup/api/counts", include_in_schema=False)
async def count_works_batch(body: CountsRequest) -> dict:
    """How many works match each query on openlibrary.org, in order; null for a query whose search failed."""
    limit = asyncio.Semaphore(6)

    async with httpx.AsyncClient(timeout=15) as client:

        async def count(q: str) -> int | None:
            async with limit:
                try:
                    return await count_prod_works(client, q)
                except httpx.HTTPError, KeyError, ValueError:
                    return None

        return {"counts": await asyncio.gather(*(count(q) for q in body.queries))}


@cache.memoize(
    key=lambda job_type, ocaid: cache.build_cache_key("mockup.tocky", job_type, ocaid),
    expires=7 * 24 * 60 * 60,
    cacheable=lambda key, value: bool(value["done"]),
)
async def fetch_tocky_result(job_type: Literal["description", "toc"], ocaid: str) -> dict:
    """What Tocky read off a scan, starting the job if it has none and waiting on it up to TOCKY_WAIT
    seconds; done is false while it's still running. A description job reads the covers and front and
    back matter for the blurb, review quotes and author bios; a toc job finds and reads the table of contents."""
    async with httpx.AsyncClient(timeout=TOCKY_WAIT + 15) as client:
        r = await client.post(
            f"{get_tocky_url()}/api/process",
            headers={"X-API-Key": config.get("tocky_librarian_key") or os.environ.get("TOCKY_API_KEY", "")},
            json={
                "ia_id": ocaid,
                "job_type": job_type,
                "timeout": TOCKY_WAIT,
                # Reads the TOC pages from archive.org's OCR rather than OCRing them again
                **({"extractor": {"type": "ai_extractor", "options": {"redo_ocr": False}}} if job_type == "toc" else {}),
            },
        )
    r.raise_for_status()
    job = r.json()
    if not job["done"]:
        return {"done": False}
    if job["state"] == "Errored":
        raise httpx.HTTPError(f"Tocky job {job['id']} errored")
    record = job["record"]
    if job_type == "toc":
        return {"done": True, "toc": record.get("structured_toc") or []}
    return {"done": True, "description": record.get("description"), "reviews": record.get("reviews") or [], "author_bios": record.get("author_bios") or []}


def get_tocky_url() -> str:
    """Tocky (https://github.com/internetarchive/tocky), which reads descriptions, review quotes, author bios and
    tables of contents off a book's scan, e.g. https://testing.openlibrary.org/tocky; TOCKY_URL where the config has none."""
    return config.get("tocky_url") or os.environ.get("TOCKY_URL", "")


# Librarians only, since each new book costs a Tocky job
@router.get("/mockup/api/tocky/{job_type}/{ocaid}", include_in_schema=False, dependencies=[Depends(require_librarian)])
async def tocky_result(response: Response, job_type: Literal["description", "toc"], ocaid: Annotated[str, Path(pattern=r"^[\w.-]+$")]) -> dict:
    """What Tocky found in a book's scan: see fetch_tocky_result."""
    if not get_tocky_url():
        raise HTTPException(503, "tocky_url isn't set")
    try:
        found = await fetch_tocky_result(job_type, ocaid)
    except httpx.HTTPError as e:
        raise HTTPException(502, str(e)) from e
    if found["done"]:
        response.headers["Cache-Control"] = "private, max-age=86400"
    return found
