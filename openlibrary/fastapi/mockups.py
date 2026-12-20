"""APIs for the experimental book page mockup (static/mockups/), which otherwise reads openlibrary.org directly."""

from __future__ import annotations

from typing import Annotated

import httpx
from fastapi import APIRouter, Path, Query, Response

from openlibrary.core import cache

PROD = "https://openlibrary.org"

router = APIRouter()


@cache.memoize(key="mockup.descriptions", expires=24 * 60 * 60)
async def fetch_prod_edition_descriptions(work_olid: str) -> list[dict]:
    """The editions of a work on openlibrary.org (of its first 5000) that have a description."""
    described: list[dict] = []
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
                if text:
                    described.append(
                        {
                            "key": e["key"],
                            "languages": [lang["key"] for lang in e.get("languages", [])],
                            "publish_date": e.get("publish_date"),
                            "publishers": e.get("publishers"),
                            "description": text,
                        }
                    )
            next_path = data.get("links", {}).get("next")
            url = f"{PROD}{next_path}" if next_path else None
    return described


@router.get("/mockup/api/description/{work_olid}", include_in_schema=False)
async def longest_edition_description(
    response: Response,
    work_olid: Annotated[str, Path(pattern=r"^OL\d+W$")],
    language: Annotated[list[str] | None, Query(description="Language keys, e.g. /languages/eng; any language if none")] = None,
) -> dict | None:
    """The longest description on an edition of a work on openlibrary.org, among editions in one of the
    languages. Editions listing several languages are skipped: they are often bilingual, with a blurb in
    either language."""
    response.headers["Cache-Control"] = "public, max-age=3600"
    candidates = [
        e for e in await fetch_prod_edition_descriptions(work_olid) if len(e["languages"]) <= 1 and (not language or set(e["languages"]) & set(language))
    ]
    return max(candidates, key=lambda e: len(e["description"]), default=None)
