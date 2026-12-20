"""APIs for the experimental book page mockup (static/mockups/), which otherwise reads openlibrary.org directly."""

from __future__ import annotations

from typing import Annotated

import httpx
from fastapi import APIRouter, Path, Query, Response

from openlibrary.core import cache

PROD = "https://openlibrary.org"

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
