"""
FastAPI endpoints for public_my_books_json (reading log).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel

from openlibrary.fastapi.auth import (
    AuthenticatedUser,
    get_authenticated_user,
)
from openlibrary.fastapi.models import Pagination  # noqa: TC001
from openlibrary.plugins.upstream.mybooks import ReadingLog
from openlibrary.plugins.worksearch.schemes.works import get_fulltext_min
from openlibrary.solr.query_utils import is_too_short_to_search
from openlibrary.utils.request_context import site

router = APIRouter()


def _format_logged_date(value: datetime | None) -> str | None:
    return value.strftime("%Y/%m/%d, %H:%M:%S") if value else None


class WorkData(BaseModel):
    """Work data in reading log."""

    title: str | None
    key: str
    author_keys: list[str]
    author_names: list[str]
    first_publish_year: int | None
    lending_edition_s: str | None
    edition_key: list[str] | None
    cover_id: int | None
    cover_edition_key: str | None


class ReadingLogEntry(BaseModel):
    """Single reading log entry."""

    work: WorkData
    logged_edition: str | None
    logged_date: str | None


class ReadingLogResponse(BaseModel):
    """Response model for reading log."""

    page: int
    numFound: int
    reading_log_entries: list[ReadingLogEntry]


ReadingLogKey = Literal["want-to-read", "currently-reading", "already-read", "stopped-reading"]


@router.get("/people/{username}/books/{key}.json")
async def get_public_my_books_json(
    username: Annotated[str, Path()],
    key: Annotated[ReadingLogKey, Path()],
    logged_in_user: Annotated[AuthenticatedUser | None, Depends(get_authenticated_user)],
    pagination: Annotated[Pagination, Depends()],
    q: Annotated[str, Query(min_length=0, max_length=100)] = "",
    mode: Annotated[str, Query()] = "everything",
) -> ReadingLogResponse:
    """Get public reading log for a user.

    Returns the user's reading log if:
    1. The user's readlog is public (preferences.public_readlog == 'yes')
    2. The requesting user is the same as the requested username

    Otherwise returns an error.
    """

    if is_too_short_to_search(q):
        q = ""

    current_site = site.get()
    user_obj = current_site.get("/people/%s" % username)

    if not user_obj:
        raise HTTPException(
            status_code=404,
            detail="User not found",
        )

    is_public = user_obj.preferences().get("public_readlog", "no") == "yes"

    if not is_public and (not logged_in_user or logged_in_user.username != username):
        raise HTTPException(
            status_code=403,
            detail="This reading log is private",
        )

    fq = None
    if mode == "ebooks":
        fq = [f"ebook_access:[{get_fulltext_min()} TO *]"]

    page = pagination.page or 1
    readlog = ReadingLog(user=user_obj)
    logged_book_data = await readlog.get_works_async(key, page, pagination.limit, q=q, fq=fq)

    records_json = [
        ReadingLogEntry(
            work=WorkData(
                title=w.get("title"),
                key=w.key,
                author_keys=["/authors/" + k for k in w.get("author_key", [])],
                author_names=w.get("author_name", []),
                first_publish_year=w.get("first_publish_year") or None,
                lending_edition_s=w.get("lending_edition_s") or None,
                edition_key=w.get("edition_key") or None,
                cover_id=w.get("cover_i") or None,
                cover_edition_key=w.get("cover_edition_key") or None,
            ),
            logged_edition=w.get("logged_edition") or None,
            logged_date=_format_logged_date(w.get("logged_date")),
        )
        for w in logged_book_data.docs
    ]

    if page == 1 and len(records_json) < pagination.limit:
        num_found = len(records_json)
    else:
        num_found = await readlog.count_shelf(key)

    return ReadingLogResponse(
        page=page,
        numFound=num_found,
        reading_log_entries=records_json,
    )
