from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Cookie, Depends, HTTPException, Query, Response
from pydantic import BaseModel, BeforeValidator, Field

from openlibrary.core.env import get_ol_env
from openlibrary.fastapi.auth import (
    AuthenticatedUser,
    get_authenticated_user,
    is_librarian,
    require_authenticated_user,
)
from openlibrary.fastapi.models import parse_comma_separated_list
from openlibrary.fastapi.shared.dependencies import get_fullpath
from openlibrary.fastapi.shared.nonblocking import nonblocking
from openlibrary.plugins.openlibrary.partials import (
    AffiliateLinksPartial,
    BookPageListsPartial,
    CarouselCardPartial,
    CarouselLoadMoreParams,
    CarouselPartial,
    FullTextSuggestionsPartial,
    HomeGenreParams,
    HomeGenrePartial,
    HomeMemberPartial,
    LazyCarouselParams,
    MyBooksDropperListsPartial,
    NearbyBooksParams,
    NearbyBooksPartial,
    ReadingGoalProgressPartial,
    ReadingStatePartial,
    SearchFacetsPartial,
    SubjectPublishingHistoryPartial,
    SubjectRelatedPartial,
    WorkEditionsPartial,
    WorkEditionsTablePartial,
)
from openlibrary.utils.solr import SolrUnavailableError

router = APIRouter()

# Only show partials endpoints in OpenAPI schema in local dev
SHOW_PARTIALS_IN_SCHEMA = get_ol_env().LOCAL_DEV


# The facets of the search sidebar: the keys of SEARCH_FACET_TRACK_NAMES in worksearch/facets.py
SidebarFacet = Literal[
    "language",
    "author_key",
    "subject_facet",
    "first_publish_year",
    "publisher_facet",
    "person_facet",
    "place_facet",
    "time_facet",
]


@router.get("/partials/SearchFacets.json", include_in_schema=SHOW_PARTIALS_IN_SCHEMA)
async def search_facets_partial(
    facet: Annotated[SidebarFacet, Query(description="The sidebar facet to render")],
    data: Annotated[str, Query(description="JSON-encoded data with search parameters")],
    sfw: Annotated[str | None, Cookie()] = None,
    is_librarian: Annotated[bool, Depends(is_librarian)] = False,
) -> dict:
    """
    Get the HTML of one search sidebar facet, and of the selected facets.

    The data parameter should contain:
    - param: dict with search parameters (q, author_key, subject_facet, etc.)
    - path: str, required: the page the facet links point at (e.g., '/search')
    - query: str (e.g., '?q=python')
    """
    try:
        parsed_data = json.loads(data)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON in data parameter")
    if not isinstance(parsed_data, dict):
        raise HTTPException(status_code=422, detail="data must be a JSON object")
    # Only the caller knows which page the facet links belong on. Without a path,
    # changequery() falls back to web.ctx.path, which under FastAPI is a startup placeholder.
    path = parsed_data.get("path")
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
        raise HTTPException(status_code=422, detail="data.path is required: the path of the page the facet links point at, e.g. '/search'")

    return await SearchFacetsPartial.generate_async(facet=facet, data=parsed_data, sfw=sfw == "yes", show_merge_authors=is_librarian)


@router.get("/partials/SubjectPublishingHistory.json", include_in_schema=SHOW_PARTIALS_IN_SCHEMA)
async def subject_publishing_history_partial(
    key: Annotated[str, Query(description="Subject key (e.g. /subjects/cooking)")],
) -> dict:
    """
    Get the subject page's publishing-history chart HTML.
    """
    return await SubjectPublishingHistoryPartial.generate_async(key=key)


@router.get("/partials/SubjectRelated.json", include_in_schema=SHOW_PARTIALS_IN_SCHEMA)
async def subject_related_partial(
    key: Annotated[str, Query(description="Subject key (e.g. /subjects/cooking)")],
) -> dict:
    """
    Get the subject page's related subjects/places/people/times widget HTML.
    """
    return await SubjectRelatedPartial.generate_async(key=key)


@router.get("/partials/AffiliateLinks.json", include_in_schema=SHOW_PARTIALS_IN_SCHEMA)
async def affiliate_links_partial(
    title: Annotated[str, Query(description="Book title")],
    isbn: Annotated[str | None, Query(description="ISBN-13 or ISBN-10")] = None,
    asin: Annotated[str | None, Query(description="Amazon ASIN")] = None,
    prices: Annotated[bool, Query(description="Whether to fetch live prices")] = False,
) -> dict:
    """
    Get affiliate links HTML for a book.
    """
    return await AffiliateLinksPartial.generate_async(
        title=title,
        isbn=isbn,
        asin=asin,
        prices=prices,
    )


@router.get("/partials/BPListsSection.json", include_in_schema=SHOW_PARTIALS_IN_SCHEMA)
async def book_page_lists_partial(
    workId: Annotated[str, Query(description="Work ID (e.g., /works/OL53924W)")] = "",
    editionId: Annotated[str, Query(description="Edition ID (e.g., /books/OL7353617M)")] = "",
    user: Annotated[AuthenticatedUser | None, Depends(get_authenticated_user)] = None,
) -> dict:
    """
    Get book page lists section HTML.

    At least one of workId or editionId must be provided.
    """
    return await BookPageListsPartial.generate_async(workId=workId, editionId=editionId, user=user)


@router.get("/partials/FulltextSearchSuggestion.json", include_in_schema=SHOW_PARTIALS_IN_SCHEMA)
async def fulltext_search_suggestion_partial(
    response: Response,
    data: Annotated[str, Query(description="Search query string")],
    exclude: Annotated[str, Query(description="Comma-separated IA identifiers already shown on the page; their hits are skipped")] = "",
    provider_pref: Annotated[str | None, Query(alias="providerPref", description="Provider preference order")] = None,
) -> dict:
    """
    Get full-text search suggestions HTML.

    The data parameter is the raw search query string.
    """
    result = await FullTextSuggestionsPartial.generate_async(query=data, exclude=filter(None, exclude.split(",")))

    if not result.has_error:
        response.headers["Cache-Control"] = "public, max-age=300"

    return result.body


@router.get("/partials/ReadingGoalProgress.json", include_in_schema=SHOW_PARTIALS_IN_SCHEMA)
async def reading_goal_progress_partial(
    user: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
    year: Annotated[int | None, Query(description="Year for reading goal (defaults to current year)")] = None,
) -> dict:
    """
    Get reading goal progress HTML for the current user.

    The year parameter is optional; defaults to the current year.
    """
    return await ReadingGoalProgressPartial.generate_async(
        username=user.username,
        year=year or datetime.now().year,
    )


@router.get("/partials/MyBooksDropperLists.json", include_in_schema=SHOW_PARTIALS_IN_SCHEMA)
async def my_books_dropper_lists_partial(
    user: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
) -> dict:
    """
    Get the current user's lists.

    Returns:
    - listData: dict mapping list keys to their members and names
    """
    # Despite the fact we are not yet using the user directly, it gives us faster
    # auth checking and api documentation.
    return MyBooksDropperListsPartial.generate()


MAX_READING_STATE_WORKS = 100
WORK_OLID = re.compile(r"^OL\d+W$")
EDITION_OLID = re.compile(r"^OL\d+M$")
WORK_EDITIONS_TABLE_SORTS = Literal["ebook_access desc,new", "ebook_access asc,new", "new", "old"]


def parse_work_olids(v: str | list[str]) -> list[str]:
    """Comma-separated work OLIDs; anything that is not one is a 422, not a 500."""
    olids = [olid.strip() for olid in parse_comma_separated_list(v) if olid.strip()]
    if bad := [olid for olid in olids if not WORK_OLID.match(olid)]:
        raise ValueError(f"Not a work OLID: {bad[0]}")
    return olids


def parse_work_olid(v: str) -> str:
    """One work OLID; anything else is a 422, not a 500."""
    olid = v.strip()
    if not WORK_OLID.match(olid):
        raise ValueError(f"Not a work OLID: {v}")
    return olid


def parse_optional_edition_olid(v: str | None) -> str | None:
    """Optional edition OLID; blank becomes None, anything else not matching OL123M is a 422."""
    if not v or not (olid := v.strip()):
        return None
    if not EDITION_OLID.match(olid):
        raise ValueError(f"Not an edition OLID: {v}")
    return olid


class WorkEditionsResponse(BaseModel):
    editions: list[str]


class WorkEditionsTableParams(BaseModel):
    work_id: Annotated[str, BeforeValidator(parse_work_olid), Field(description="A work OLID, e.g. OL1W")]
    q: Annotated[str, Field(max_length=200, description="Edition search filter")] = ""
    offset: Annotated[int, Field(ge=0, le=50000, description="Zero-based row offset")] = 0
    limit: Annotated[int, Field(ge=1, le=100, description="Page size (1..100)")] = 10
    ebooks_only: Annotated[bool, Field(description="Filter to readable/borrowable editions")] = False
    sort: Annotated[WORK_EDITIONS_TABLE_SORTS, Field(description="Solr sort key")] = "ebook_access desc,new"
    selected_edition: Annotated[str | None, BeforeValidator(parse_optional_edition_olid), Field(description="Optional highlighted edition OLID")] = None
    redirect_to: Annotated[str, Field(max_length=500, description="Safe relative path for return forms")] = ""


class WorkEditionsTableResponse(BaseModel):
    rows: str
    num_found: int


@router.get("/partials/WorkEditionsTable.json", include_in_schema=SHOW_PARTIALS_IN_SCHEMA)
def work_editions_table_partial(
    params: Annotated[WorkEditionsTableParams, Query()],
    user: Annotated[AuthenticatedUser | None, Depends(get_authenticated_user)] = None,
) -> WorkEditionsTableResponse:
    """Render one paginated, filtered, and sorted slice of a work's editions table."""
    try:
        data = WorkEditionsTablePartial.generate(
            params.work_id,
            q=params.q,
            offset=params.offset,
            limit=params.limit,
            ebooks_only=params.ebooks_only,
            sort=params.sort,
            selected_edition=params.selected_edition,
            redirect_to=params.redirect_to,
            auth_user=user,
        )
    except (RuntimeError, SolrUnavailableError) as err:
        raise HTTPException(status_code=503, detail="Editions search temporarily unavailable") from err
    return WorkEditionsTableResponse(**data)


@router.get("/partials/WorkEditions.json", include_in_schema=SHOW_PARTIALS_IN_SCHEMA)
def work_editions_partial(
    work_id: Annotated[str, BeforeValidator(parse_work_olid), Query(description="A work OLID, e.g. OL1W")],
) -> WorkEditionsResponse:
    """
    Every edition OLID of a work.

    The shelf popover asks on open: a list records the edition the reader was looking at,
    so a list holding any edition of this work already holds the book. Not reader-specific,
    and the same answer for everyone.
    """
    return WorkEditionsResponse(**WorkEditionsPartial.generate(work_id))


class ReadingStateEntry(BaseModel):
    shelf: int | None
    rating: int | None
    read_date: str | None
    event_id: int | None


class ReadingStateResponse(BaseModel):
    user_key: str
    works: dict[str, ReadingStateEntry]


@nonblocking
@router.get("/partials/ReadingState.json", include_in_schema=SHOW_PARTIALS_IN_SCHEMA)
async def reading_state_partial(
    user: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
    work_ids: Annotated[
        list[str],
        BeforeValidator(parse_work_olids),
        Query(description="Comma-separated work OLIDs, e.g. OL1W,OL2W", max_length=MAX_READING_STATE_WORKS),
    ],
) -> ReadingStateResponse:
    """
    The current user's shelf, rating and last finish date for each work, keyed by OLID.

    Every requested work is present, with nulls where the reader has no state.
    book-state.js hydrates carousel shelf buttons from this.
    """
    states = await ReadingStatePartial.generate_async(user.username, work_ids)
    return ReadingStateResponse(user_key=user.user_key, works={olid: ReadingStateEntry(**state) for olid, state in states.items()})


@router.get("/partials/LazyCarousel.json", include_in_schema=SHOW_PARTIALS_IN_SCHEMA)
async def lazy_carousel_partial(
    params: Annotated[LazyCarouselParams, Query()],
    full_path: Annotated[str, Depends(get_fullpath)],
) -> dict:
    """
    Get lazily-loaded carousel HTML.
    TODO: Drop the lazy naming. Partials always load later.
    """
    return await CarouselPartial.generate_async(params=params, full_path=full_path)


@router.get("/partials/HomeGenre.json", include_in_schema=SHOW_PARTIALS_IN_SCHEMA)
async def home_genre_partial(params: Annotated[HomeGenreParams, Query()]) -> dict:
    """Get the shelf HTML for one genre in the home page's "Browse the stacks"."""
    return await HomeGenrePartial.generate_async(params=params)


@router.get("/partials/HomeMember.json", include_in_schema=SHOW_PARTIALS_IN_SCHEMA)
def home_member_partial(
    user: Annotated[AuthenticatedUser | None, Depends(get_authenticated_user)],
    part: Annotated[Literal["loans", "shelves"], Query(description="Which half of the section")] = "loans",
    s3: Annotated[str | None, Cookie(include_in_schema=False)] = None,
) -> dict:
    """One half of the signed-in reader's own top of the home page: `loans` is their loans and ready holds
    and the books they borrowed lately, `shelves` their Currently Reading and Want to Read books with a copy free now. Empty when signed out."""
    if not user:
        return {"partials": ""}
    return HomeMemberPartial.generate(user.username, part, s3_cookie=s3)


@router.get("/partials/NearbyBooks.json", include_in_schema=SHOW_PARTIALS_IN_SCHEMA)
async def nearby_books_partial(
    params: Annotated[NearbyBooksParams, Query()],
    full_path: Annotated[str, Depends(get_fullpath)],
) -> dict:
    """
    Get the book page's "Nearby Books" (DDC shelf-adjacency) carousel HTML.
    """
    return await NearbyBooksPartial.generate_async(params=params, full_path=full_path)


@router.get("/partials/CarouselLoadMore.json", include_in_schema=SHOW_PARTIALS_IN_SCHEMA)
async def carousel_load_more_partial(
    params: Annotated[CarouselLoadMoreParams, Query()],
    full_path: Annotated[str, Depends(get_fullpath)],
) -> dict:
    """
    Get additional carousel card HTML for paginated carousels.

    Parameters (query string) are defined by CarouselLoadMoreParams:
    queryType (SEARCH | BROWSE | TRENDING | SUBJECTS), q, limit, page,
    sorts, subject, hasFulltextOnly, key, layout, published_in.
    """
    return await CarouselCardPartial.generate_async(params=params, full_path=full_path)
