"""APIs for the experimental book page mockup (static/mockups/), which otherwise reads openlibrary.org directly."""

from __future__ import annotations

import asyncio
import os
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import BaseModel, Field

from infogami import config
from openlibrary.core import cache, infobase_async
from openlibrary.core.async_db import fetch_all
from openlibrary.core.follows import PubSub
from openlibrary.fastapi.auth import AuthenticatedUser, require_authenticated_user, require_librarian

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
            json={"ia_id": ocaid, "job_type": job_type, "timeout": TOCKY_WAIT},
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


SHELF_NAMES = {1: "Want to Read", 2: "Currently Reading", 3: "Already Read", 4: "Stopped Reading"}
CHECK_IN_NAMES = {1: "start", 2: "update", 3: "finish"}


def to_edition_key(edition_id: int | None) -> str | None:
    """bookshelves tables store a missing edition as NULL or -1."""
    return f"/books/OL{edition_id}M" if edition_id and edition_id > 0 else None


def get_seed_key(seed: dict | str) -> str | None:
    """A list seed is a key, a reference, or a reference with notes ({"thing": {"key": ...}, "notes": ...})."""
    if isinstance(seed, str):
        return seed
    return seed.get("key") or (seed.get("thing") or {}).get("key")


# Books either side of this one in a list's card
LIST_NEIGHBOURS = 10


async def find_lists_with_work(username: str, work_key: str) -> list[dict]:
    """The reader's lists that have the work, or one of its editions, as a seed, with that seed's notes."""
    prefix = f"/people/{username}/lists/"
    rows = await fetch_all(
        "SELECT key FROM thing WHERE key LIKE %(pattern)s AND type = (SELECT id FROM thing WHERE key = '/type/list')",
        {"pattern": prefix.replace("%", r"\%") + "%"},
    )
    lists = await infobase_async.get_many(row["key"] for row in rows if row["key"].startswith(prefix))
    edition_keys = {key for lst in lists.values() for seed in lst.get("seeds") or [] if (key := get_seed_key(seed)) and key.startswith("/books/")}
    editions = await infobase_async.get_many(edition_keys)
    of_work = {key for key, edition in editions.items() if any(w.get("key") == work_key for w in edition.get("works") or [])} | {work_key}
    work_of = {key: (edition.get("works") or [{}])[0].get("key") for key, edition in editions.items()}
    found = []
    for key, lst in lists.items():
        seeds = lst.get("seeds") or []
        index = next((i for i, s in enumerate(seeds) if get_seed_key(s) in of_work), None)
        if index is None:
            continue
        seed = seeds[index]
        notes = seed.get("notes") if isinstance(seed, dict) else None
        # The works either side of this one, for the list's card
        near = [get_seed_key(s) for s in seeds[max(0, index - LIST_NEIGHBOURS) : index + LIST_NEIGHBOURS + 1]]
        books = list(dict.fromkeys(k if k.startswith("/works/") else work_of.get(k) for k in near if k and k.startswith(("/works/", "/books/"))))
        found.append(
            {
                "key": key,
                "name": lst.get("name") or "Untitled list",
                "seed": get_seed_key(seed),
                "notes": notes,
                "seed_count": len(seeds),
                "books": [b for b in books if b],
                "editions": [k for k in near if k and k.startswith("/books/")],
            }
        )
    return found


# Books either side of this one in the shelf card
SHELF_NEIGHBOURS = 10


async def find_shelf_neighbours(username: str, work_id: int, bookshelf_id: int) -> dict:
    """The reader's shelf around the work. Already Read is in the order they read its books: by their latest finish
    date, else the date they shelved it; other shelves are in the order books were added."""
    rows = await fetch_all(
        "SELECT b.work_id, b.edition_id, b.created, MAX(e.event_date) AS finished FROM bookshelves_books b "
        "LEFT JOIN bookshelves_events e ON e.username = b.username AND e.work_id = b.work_id AND e.event_type = 3 "
        "WHERE b.username = %(username)s AND b.bookshelf_id = %(bookshelf_id)s GROUP BY b.work_id, b.edition_id, b.created",
        {"username": username, "bookshelf_id": bookshelf_id},
    )
    already_read = bookshelf_id == 3
    books = sorted(
        (
            {
                "key": f"/works/OL{row['work_id']}W",
                "edition": to_edition_key(row["edition_id"]),
                "date": (already_read and row["finished"]) or row["created"].date().isoformat(),
                "finished": row["finished"] if already_read else None,
            }
            for row in rows
        ),
        key=lambda b: b["date"],
    )
    i = next((i for i, b in enumerate(books) if b["key"] == f"/works/OL{work_id}W"), 0)
    start = max(0, i - SHELF_NEIGHBOURS)
    # Placed in its year only by when it was finished
    year = books[i]["finished"][:4] if books and books[i]["finished"] else None
    same_year = [b for b in books if b["finished"] and b["finished"][:4] == year]
    return {
        "shelf": SHELF_NAMES.get(bookshelf_id),
        "year": year,
        "year_position": same_year.index(books[i]) + 1 if year else 0,
        "year_total": len(same_year),
        "books": books[start : i + SHELF_NEIGHBOURS + 1],
    }


async def find_reads(username: str) -> list[dict]:
    """Every book the reader has finished, oldest first, once per finish date."""
    rows = await fetch_all(
        "SELECT work_id, edition_id, event_date FROM bookshelves_events WHERE username = %(username)s AND event_type = 3 ORDER BY event_date",
        {"username": username},
    )
    return [{"key": f"/works/OL{row['work_id']}W", "edition": to_edition_key(row["edition_id"]), "date": row["event_date"]} for row in rows]


@router.get("/mockup/api/you/works/OL{work_id}W", include_in_schema=False)
async def you_and_yours(
    work_id: Annotated[int, Path(gt=0)],
    user: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
    response: Response,
) -> dict:
    """Everything tying the logged-in reader to a work: shelf, check-ins, rating, notes, lists, and the shelves, ratings and
    finish dates of people they follow whose reading logs are public (the rule their feed follows)."""
    username = user.username
    params = {"username": username, "work_id": work_id}
    shelves = await fetch_all(
        "SELECT bookshelf_id, edition_id, created FROM bookshelves_books WHERE username = %(username)s AND work_id = %(work_id)s",
        params,
    )
    check_ins = await fetch_all(
        "SELECT event_type, event_date, edition_id FROM bookshelves_events WHERE username = %(username)s AND work_id = %(work_id)s ORDER BY event_date",
        params,
    )
    ratings = await fetch_all("SELECT rating, created FROM ratings WHERE username = %(username)s AND work_id = %(work_id)s", params)
    notes = await fetch_all(
        "SELECT edition_id, notes, updated FROM booknotes WHERE username = %(username)s AND work_id = %(work_id)s ORDER BY updated DESC",
        params,
    )
    following = [f["publisher"] for f in await PubSub.get_following(username, exclude_disabled=True)]
    friends: dict[str, dict] = {}
    if following:
        friend_params = {"usernames": following, "work_id": work_id}
        for row in await fetch_all(
            "SELECT username, bookshelf_id, created FROM bookshelves_books WHERE work_id = %(work_id)s AND username = ANY(%(usernames)s)",
            friend_params,
        ):
            friends.setdefault(row["username"], {})["shelf"] = SHELF_NAMES.get(row["bookshelf_id"])
            friends[row["username"]]["shelved"] = row["created"].isoformat()
        for row in await fetch_all(
            "SELECT username, rating FROM ratings WHERE work_id = %(work_id)s AND username = ANY(%(usernames)s)",
            friend_params,
        ):
            friends.setdefault(row["username"], {})["rating"] = row["rating"]
        for row in await fetch_all(
            "SELECT username, MAX(event_date) AS event_date FROM bookshelves_events "
            "WHERE work_id = %(work_id)s AND event_type = 3 AND username = ANY(%(usernames)s) GROUP BY username",
            friend_params,
        ):
            friends.setdefault(row["username"], {})["finished"] = row["event_date"]
    response.headers["Cache-Control"] = "private, no-store"
    return {
        "username": username,
        "shelves": [
            {
                "shelf": SHELF_NAMES.get(row["bookshelf_id"]),
                "edition": to_edition_key(row["edition_id"]),
                "shelved": row["created"].isoformat(),
            }
            for row in shelves
        ],
        "check_ins": [
            {"type": CHECK_IN_NAMES.get(row["event_type"]), "date": row["event_date"], "edition": to_edition_key(row["edition_id"])} for row in check_ins
        ],
        "rating": ratings[0]["rating"] if ratings else None,
        "notes": [{"edition": to_edition_key(row["edition_id"]), "notes": row["notes"], "updated": row["updated"].isoformat()} for row in notes],
        "lists": await find_lists_with_work(username, f"/works/OL{work_id}W"),
        "reads": await find_reads(username),
        "shelf_books": await find_shelf_neighbours(username, work_id, shelves[0]["bookshelf_id"]) if shelves else None,
        "friends": [{"username": name, **info} for name, info in sorted(friends.items())],
    }
