"""
This file should be for internal APIs which Open Library requires for
its experience. This does not include public facing APIs with LTS
(long term support)

# Will include code from openlibrary.plugins.openlibrary.api
"""

from __future__ import annotations

import io
import re
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlencode

import qrcode
from fastapi import APIRouter, Depends, Form, HTTPException, Path, Query, Request, Response, status
from pydantic import BaseModel, BeforeValidator, Field
from starlette.responses import RedirectResponse

from openlibrary import accounts
from openlibrary.core import lending
from openlibrary.core.admin import get_unique_logins_since
from openlibrary.core.bestbook import Bestbook
from openlibrary.core.env import get_ol_env
from openlibrary.core.follows import Follow, PubSub
from openlibrary.core.models import Booknotes, Bookshelves
from openlibrary.core.observations import get_observation_metrics
from openlibrary.core.ratings import Ratings, WorkRatingsSummary
from openlibrary.fastapi.auth import (
    AuthenticatedUser,
    get_authenticated_user,
    require_authenticated_user,
)
from openlibrary.fastapi.models import (
    Pagination,
    parse_comma_separated_list,
)
from openlibrary.fastapi.shared.nonblocking import nonblocking
from openlibrary.plugins.openlibrary.api import (
    bestbook_award,
    get_bookshelves_summary,
    get_editions_data,
    get_price_data_async,
    get_works_data_async,
    process_work_bookshelves,
)
from openlibrary.plugins.upstream.utils import is_safe_redirect
from openlibrary.utils import extract_numeric_id_from_olid
from openlibrary.views.loanstats import SINCE_DAYS, TRENDING_NOW_LIMIT, get_trending_books

SHOW_INTERNAL_IN_SCHEMA = get_ol_env().LOCAL_DEV
router = APIRouter(tags=["internal"], include_in_schema=SHOW_INTERNAL_IN_SCHEMA)
DAY_SECONDS = 60 * 60 * 24

# Valid period values — mirrors SINCE_DAYS keys
# IMPORTANT: Keep this Literal in sync with the keys of views.loanstats.SINCE_DAYS!
# This guarantees that our path parameter validated by FastAPI is always
# a safe dictionary key when we pass it to the legacy backend function.
TrendingPeriod = Literal["now", "daily", "weekly", "monthly", "yearly", "forever"]


class AvailabilityStatusV2(BaseModel):
    """Model matching the shape of book availability data returned by IA/Lending."""

    status: str = Field(..., description="Availability status of the book")
    # error_message: str | None = None

    available_to_browse: bool | None = None
    available_to_borrow: bool | None = None
    available_to_waitlist: bool | None = None

    is_printdisabled: bool | None = None
    is_readable: bool | None = None
    is_lendable: bool | None = None
    is_previewable: bool = False
    is_restricted: bool = False
    is_browseable: bool | None = None

    identifier: str | None = None
    isbn: str | None = None
    oclc: str | None = None
    openlibrary_work: str | None = None
    openlibrary_edition: str | None = None

    last_loan_date: str | None = None
    num_waitlist: str | None = None
    last_waitlist_date: str | None = None

    model_config = {"extra": "allow"}


AvailabilityIDType = Literal["openlibrary_work", "openlibrary_edition", "identifier"]


class AvailabilityRequest(BaseModel):
    """Request body for bulk book availability queries (POST)."""

    ids: Annotated[list[str], Field(..., min_length=1, description="List of identifiers")]


@router.get(
    "/availability/v2",
    response_model=dict[str, AvailabilityStatusV2],
    description="Returns availability status for one or more books",
)
async def get_book_availability(
    id_type: Annotated[AvailabilityIDType, Query(alias="type", description="Type of the identifiers")],
    ids: Annotated[
        list[str],
        BeforeValidator(parse_comma_separated_list),
        Query(min_length=1, description="Comma-separated list of IDs (e.g. OL123W, ISBN, ocaid)"),
    ],
) -> dict:
    return await lending.get_availability_async(id_type, ids)


@router.post(
    "/availability/v2",
    response_model=dict[str, AvailabilityStatusV2],
    description="Returns availability status for one or more books",
)
async def post_book_availability(
    id_type: Annotated[AvailabilityIDType, Query(alias="type")],
    request: AvailabilityRequest,
) -> dict:
    return await lending.get_availability_async(id_type, request.ids)


class TrendingRequestParams(Pagination):
    limit: int | None = Field(None, ge=0, le=1000, description="Maximum number of results per page.")  # type: ignore[assignment]
    hours: int = Field(0, ge=0, description="Custom number of hours to look back.")
    days: int = Field(0, ge=0, description="Custom number of days to look back.")
    sort_by_count: bool = Field(True, description="Sort results by total log count (most-logged first).")
    minimum: int = Field(0, ge=0, description="Minimum log count a book must have to be included.")
    fields: Annotated[list[str] | None, BeforeValidator(parse_comma_separated_list)] = Field(
        None,
        description="Comma-separated list of Solr fields to include in each work.",
    )


class SolrWork(BaseModel):
    key: str
    title: str | None = None
    author_name: list[str] | None = None

    model_config = {"extra": "allow"}


class TrendingResponse(BaseModel):
    query: str = Field(..., description="Echo of the request path, e.g. /trending/daily")
    works: list[SolrWork] = Field(..., description="Trending work documents from Solr")
    days: int | None = Field(default=None, description="Look-back window in days (None = all-time)")
    hours: int = Field(..., description="Look-back window in hours")


@router.get(
    "/trending/{period}.json",
    response_model=TrendingResponse,
    response_model_exclude_none=True,
    description="Returns works sorted by recent activity (reads, loans, etc.)",
)
async def trending_books_api(
    period: Annotated[TrendingPeriod, Path(description="The time period for trending books")],
    params: Annotated[TrendingRequestParams, Query()],
) -> TrendingResponse:
    """Fetch trending books for the given period."""
    # ``period`` is always a key in SINCE_DAYS — guaranteed by the Literal type above.
    since_days: int | None = SINCE_DAYS.get(period, params.days)
    limit = params.limit if params.limit is not None else (TRENDING_NOW_LIMIT if period == "now" else 100)

    works = await get_trending_books(
        since_days=since_days,
        since_hours=params.hours,
        limit=limit,
        page=params.page,
        sort_by_count=params.sort_by_count,
        minimum=params.minimum,
        fields=params.fields,
    )

    return TrendingResponse(
        query=f"/trending/{period}",
        works=[SolrWork(**dict(work)) for work in works],
        days=since_days,
        hours=params.hours,
    )


@router.get("/browse.json")
async def browse(
    pagination: Annotated[Pagination, Depends()],
    q: Annotated[str, Query()] = "",
    subject: Annotated[str, Query()] = "",
    sorts: Annotated[list[str], BeforeValidator(parse_comma_separated_list), Query()] = [],  # noqa: B006
) -> dict:
    """
    Dynamically fetches the next page of books and checks if they are
    available to be borrowed from the Internet Archive without having
    to reload the whole web page.
    """

    url = lending.compose_ia_url(
        query=q,
        limit=pagination.limit,
        page=pagination.page,
        subject=subject,
        sorts=sorts,
    )

    works = await lending.get_available_async(url=url) if url else []
    return {"query": url, "works": [work.dict() for work in works]}


class RatingsSummary(BaseModel):
    average: float | None = Field(default=None, description="Mean star rating, or null if the work is unrated")
    count: int = Field(default=0, description="Number of ratings")
    sortable: float | None = Field(default=None, exclude_if=lambda v: v is None, description="Bayesian lower bound used to sort by rating; omitted if unrated")


class RatingsResponse(BaseModel):
    summary: RatingsSummary
    counts: dict[str, int] = Field(..., description="Number of ratings per star value, keyed '1' to '5'")

    @classmethod
    def from_work_summary(cls, stats: WorkRatingsSummary | None) -> RatingsResponse:
        if not stats:
            return cls(summary=RatingsSummary(), counts={str(star): 0 for star in range(1, 6)})
        return cls(
            summary=RatingsSummary(average=stats["ratings_average"], count=stats["ratings_count"], sortable=stats["ratings_sortable"]),
            counts={str(star): stats[f"ratings_count_{star}"] for star in range(1, 6)},  # type: ignore[literal-required]
        )


@nonblocking
@router.get("/works/OL{work_id}W/ratings.json")
async def get_ratings(work_id: Annotated[int, Path()]) -> RatingsResponse:
    """Get ratings summary for a work."""
    return RatingsResponse.from_work_summary(await Ratings.get_work_ratings_summary(work_id))


@router.post("/works/OL{work_id}W/ratings.json")
async def post_ratings(
    work_id: Annotated[int, Path(gt=0)],
    user: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
    rating: Annotated[int | None, Form(ge=1, le=5)] = None,
    edition_id: Annotated[str | None, Form()] = None,
) -> dict[str, str]:
    """Register or remove a rating for a work.

    If rating is None, the existing rating is removed.
    If rating is provided, it must be in the valid range (1-5).
    """
    resolved_edition_id = int(extract_numeric_id_from_olid(edition_id)) if edition_id else None

    if rating is None:
        await Ratings.remove(user.username, work_id)
        return {"success": "removed rating"}

    await Ratings.add(
        username=user.username,
        work_id=work_id,
        rating=rating,
        edition_id=resolved_edition_id,
    )
    return {"success": "rating added"}


class BooknoteResponse(BaseModel):
    success: str = Field(..., description="Status message")


@nonblocking
@router.post("/works/OL{work_id}W/notes", response_model=BooknoteResponse)
@router.post("/works/OL{work_id}W/notes.json", response_model=BooknoteResponse)
async def booknotes_post(
    work_id: Annotated[int, Path(gt=0)],
    user: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
    notes: Annotated[str | None, Form()] = None,
    edition_id: Annotated[str | None, Form(pattern=r"(?i)^OL\d+M$")] = None,
) -> BooknoteResponse:
    """
    Add or remove a note for a work (and optionally a specific edition).

    - If `notes` is provided: create or update the note.
    - If `notes` is omitted: remove the existing note.
    """
    resolved_edition_id = Booknotes.NULL_EDITION_VALUE
    if edition_id:
        resolved_edition_id = int(extract_numeric_id_from_olid(edition_id))

    if not notes:
        await Booknotes.remove(user.username, work_id, edition_id=resolved_edition_id)
        return BooknoteResponse(success="removed note")

    await Booknotes.add(
        username=user.username,
        work_id=work_id,
        notes=notes,
        edition_id=resolved_edition_id,
    )
    return BooknoteResponse(success="note added")


@nonblocking
@router.get("/works/OL{work_id}W/bookshelves.json")
async def get_work_bookshelves(work_id: Annotated[int, Path(gt=0)]) -> dict:
    """Get reading-log shelf counts for a work."""
    return await get_bookshelves_summary(work_id)


@router.post("/works/OL{work_id}W/bookshelves.json")
async def post_work_bookshelves(
    work_id: Annotated[int, Path(gt=0)],
    user: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
    bookshelf_id: Annotated[str | None, Form()] = None,
    edition_id: Annotated[str | None, Form(pattern=r"(?i)^(?:/books/)?OL\d+M$")] = None,
    dont_remove: Annotated[bool | None, Form()] = None,
) -> dict:
    """Add a work to, move a work between, or remove a work from a reading-log shelf."""
    return await process_work_bookshelves(
        username=user.username,
        work_id=work_id,
        bookshelf_id=bookshelf_id,
        edition_id=edition_id,
        dont_remove=dont_remove or False,
    )


class OwnedResponse(BaseModel):
    owned: bool = Field(..., description="Whether the authenticated user owns this work")
    rows_affected: int = Field(default=0, description="Number of owned-shelf rows changed by the request")


@router.get("/works/OL{work_id}W/owned.json", response_model=OwnedResponse)
async def get_work_owned(
    work_id: Annotated[int, Path(gt=0)],
    user: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
) -> OwnedResponse:
    """Whether the authenticated user owns this work (#7293)."""
    return OwnedResponse(owned=await Bookshelves.is_owned(user.username, work_id))


@router.post("/works/OL{work_id}W/owned.json", response_model=OwnedResponse)
async def post_work_owned(
    work_id: Annotated[int, Path(gt=0)],
    user: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
    owned: Annotated[bool, Form()] = True,
    edition_id: Annotated[str | None, Form(pattern=r"(?i)^(?:/books/)?OL\d+M$")] = None,
) -> OwnedResponse:
    """Mark a work as owned, or remove the owned record.

    Ownership is orthogonal to the reading-log shelves and private by default.
    Marking a book owned requires ``edition_id`` — an owned record always names a
    specific edition (#7293). Posting ``owned=false`` removes the record.
    """
    if not owned:
        rows = await Bookshelves.remove_owned(user.username, work_id)
        return OwnedResponse(owned=False, rows_affected=rows or 0)
    if not edition_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="edition_id is required to mark a book as owned",
        )
    resolved_edition_id = int(extract_numeric_id_from_olid(edition_id))
    rows = await Bookshelves.add_owned(user.username, work_id, resolved_edition_id)
    return OwnedResponse(owned=True, rows_affected=rows)


class PaginatedGroupEntryResponse(BaseModel):
    links: dict[str, str]
    size: int
    entries: list[dict]


@router.get("/works/OL{work_id}W/editions.json", response_model=PaginatedGroupEntryResponse, response_model_exclude_none=True)
def work_editions(
    request: Request,
    work_id: Annotated[int, Path(ge=0)],
    limit: Annotated[int, Query(ge=0, le=1000, description="Maximum number of editions to return")] = 50,
    offset: Annotated[int, Query(ge=0, description="Number of editions to skip")] = 0,
) -> PaginatedGroupEntryResponse:
    """Get paginated editions for a work."""
    data = get_editions_data(
        f"/works/OL{work_id}W",
        url=request.url,
        limit=limit,
        offset=offset,
    )
    if data is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return PaginatedGroupEntryResponse(**data)


@router.get("/authors/OL{author_id}A/works.json", response_model=PaginatedGroupEntryResponse, response_model_exclude_none=True)
async def author_works(
    request: Request,
    author_id: Annotated[int, Path(ge=0)],
    limit: Annotated[int, Query(ge=0, le=1000, description="Maximum number of works to return")] = 50,
    offset: Annotated[int, Query(ge=0, description="Number of works to skip")] = 0,
) -> PaginatedGroupEntryResponse:
    """Get paginated works for an author."""
    data = await get_works_data_async(
        f"/authors/OL{author_id}A",
        url=request.url,
        limit=limit,
        offset=offset,
    )
    if data is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return PaginatedGroupEntryResponse(**data)


@router.get("/qrcode")
def create_qrcode(
    request: Request,
    path: Annotated[str, Query()] = "/",
) -> Response:
    """Create a QR code PNG for an Open Library path."""
    qr_url = f"{request.url.scheme}://{request.url.netloc}{path}"
    img = qrcode.make(qr_url)
    with io.BytesIO() as buf:
        img.save(buf, format="PNG")
        return Response(
            content=buf.getvalue(),
            media_type="image/png",
        )


class PriceResponse(BaseModel):
    """Response model for the /prices.json endpoint."""

    amazon: dict[str, Any] = Field(default_factory=dict, description="Amazon pricing data")
    betterworldbooks: dict[str, Any] = Field(default_factory=dict, description="BetterWorldBooks pricing data")
    key: str | None = Field(None, description="Open Library edition key, if found")
    ocaid: str | None = Field(None, description="Internet Archive OCAID, if available")
    error: str | None = Field(None, description="Error message if request is invalid")

    model_config = {"extra": "allow"}


@router.get(
    "/prices.json",
    response_model=PriceResponse,
    response_model_exclude_none=True,
    description="Returns pricing data for a book from Amazon and BetterWorldBooks.",
)
async def price_api(
    isbn: Annotated[str | None, Query(description="ISBN-10 or ISBN-13", min_length=10, max_length=13)] = None,
    asin: Annotated[str | None, Query(description="Amazon ASIN", min_length=10, max_length=10)] = None,
) -> dict:
    """
    Returns pricing metadata from Amazon and BetterWorldBooks for a given book.
    Requires either an `isbn` or `asin` query parameter.
    """
    if not (isbn or asin):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="isbn or asin required",
        )

    return await get_price_data_async(isbn or "", asin or "")


class HideBannerRequest(BaseModel):
    """Request body for persisting a dismissed banner."""

    cookie_name: str = Field(alias="cookie-name")
    cookie_duration_days: int = Field(default=30, alias="cookie-duration-days")


class HideBannerResponse(BaseModel):
    """Response returned after a banner preference is saved."""

    success: str = "Preference saved"


@router.post("/hide_banner")
def hide_banner(data: HideBannerRequest, response: Response) -> HideBannerResponse:
    """Persist a banner dismissal in a cookie and, when applicable, user preferences."""
    # The cookie name is caller-supplied. Constrain it to a safe cookie-token
    # character set so it cannot smuggle CRLF/control characters into the
    # Set-Cookie header or name an unrelated cookie (CodeQL py/cookie-injection).
    if not re.fullmatch(r"[\w-]{1,64}", data.cookie_name):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid banner cookie name")
    if (user := accounts.get_current_user()) and data.cookie_name.startswith("yrg"):
        user.save_preferences({"yrg_banner_pref": data.cookie_name})

    response.set_cookie(
        data.cookie_name,
        "1",
        expires=data.cookie_duration_days * DAY_SECONDS,
        samesite=None,
    )
    return HideBannerResponse()


class FollowEntry(BaseModel):
    subscriber: str
    publisher: str
    disabled: bool
    updated: datetime | None = None
    created: datetime | None = None


@nonblocking
@router.get("/people/{username}/follows.json", response_model=list[FollowEntry])
async def get_patron_follows(
    username: Annotated[str, Path(pattern=r"^[^/]+$")],
    user: Annotated[AuthenticatedUser | None, Depends(get_authenticated_user)],
    redir_url: Annotated[str, Query()] = "",
) -> list[Follow] | RedirectResponse:
    if not user or user.username != username:
        return RedirectResponse(url=f"/account/login?{urlencode({'redir_url': redir_url})}", status_code=303)
    return await PubSub.get_following(username)


@router.post("/people/{username}/follows.json")
async def post_patron_follows(
    username: Annotated[str, Path(pattern=r"^[^/]+$")],
    user: Annotated[AuthenticatedUser | None, Depends(get_authenticated_user)],
    publisher: Annotated[str, Form()],
    redir_url: Annotated[str, Form()] = "/",
    state: Annotated[str, Form()] = "",
) -> RedirectResponse:
    if not user or user.username != username:
        return RedirectResponse(url=f"/account/login?{urlencode({'redir_url': redir_url})}", status_code=303)
    if not accounts.find(username=publisher):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    if state == "0":
        await PubSub.subscribe(user.username, publisher)
    else:
        await PubSub.unsubscribe(user.username, publisher)
    return RedirectResponse(url=redir_url if is_safe_redirect(redir_url) else "/", status_code=303)


async def patrons_observations():
    pass


@nonblocking
@router.get(
    "/observations.json",
    description="Returns anonymized community reviews for a list of works.",
)
async def public_observations(
    olid: Annotated[list[str], Query(description="List of Work OLIDs")] = [],  # noqa: B006, mutable defaults are safe in fastapi
) -> dict:
    """
    Public observations fetches anonymized community reviews
    for a list of works. Useful for decorating search results.
    """
    return {"observations": {w: await get_observation_metrics(w) for w in olid}}


class BestbookAwardResponse(BaseModel):
    success: bool | None = Field(None, description="Whether the award operation succeeded")
    award: int | None = Field(None, description="Award id returned by the award insert")
    rows: int | None = Field(None, description="Number of rows affected by award removal")
    errors: str | None = Field(None, description="Award operation error message")


class BestbookCountResponse(BaseModel):
    count: int = Field(..., description="Number of bestbook awards matching the filters")


BestbookAwardOp = Literal["add", "remove", "update"]


@nonblocking
@router.post(
    "/works/OL{work_id}W/awards.json",
    response_model=BestbookAwardResponse,
    response_model_exclude_none=True,
)
async def post_bestbook_award(
    work_id: Annotated[int, Path(gt=0)],
    user: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
    query_op: Annotated[BestbookAwardOp | None, Query(alias="op")] = None,
    query_edition_key: Annotated[str | None, Query(alias="edition_key")] = None,
    query_topic: Annotated[str | None, Query(alias="topic")] = None,
    query_comment: Annotated[str | None, Query(alias="comment")] = None,
    form_op: Annotated[BestbookAwardOp | None, Form(alias="op")] = None,
    form_edition_key: Annotated[str | None, Form(alias="edition_key")] = None,
    form_topic: Annotated[str | None, Form(alias="topic")] = None,
    form_comment: Annotated[str | None, Form(alias="comment")] = None,
) -> dict:
    """Store, update, or remove a bestbook award for a work."""
    """
    This endpoint accepts both form data and query parameters, and uses an op parameter to indicate the requested operation.
    This is not the preferred API design; new endpoints should use standard HTTP methods instead.
    This structure is maintained only for backward compatibility with the legacy endpoint. Do not copy this pattern for new code.
    """
    return await bestbook_award.process_bestbook_award(
        work_id=work_id,
        op=form_op if form_op is not None else query_op or "add",
        edition_key=form_edition_key if form_edition_key is not None else query_edition_key,
        topic=form_topic if form_topic is not None else query_topic,
        comment=form_comment if form_comment is not None else query_comment or "",
        username=user.username,
    )


@nonblocking
@router.get("/awards/count.json", response_model=BestbookCountResponse)
async def get_bestbook_count(
    work_id: Annotated[str | None, Query(pattern=r"^(?:/works/)?(?:OL)?[0-9]+W?$", description="Numeric work ID or work OLID, e.g. 123 or OL123W")] = None,
    username: Annotated[str | None, Query()] = None,
    topic: Annotated[str | None, Query()] = None,
) -> BestbookCountResponse:
    """Get a count of bestbook awards matching the optional filters."""
    return BestbookCountResponse(count=await Bestbook.get_count(work_id=work_id, username=username, topic=topic))


class MonthlyLoginsResponse(BaseModel):
    """Response model for the /api/monthly_logins.json endpoint."""

    loginCount: int


@router.get("/api/monthly_logins.json", response_model=MonthlyLoginsResponse)
async def monthly_logins() -> MonthlyLoginsResponse:
    """Return the cached unique monthly login count for the admin stats UI."""
    return MonthlyLoginsResponse(loginCount=await get_unique_logins_since())
