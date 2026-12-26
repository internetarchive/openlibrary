"""`/trending/{period}`: the books the community is logging, by period.

The page body is built here so web.py's handler and the FastAPI route render the
same page while both servers serve the path.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import RedirectResponse

from openlibrary.accounts import get_current_user
from openlibrary.core.bookshelves import Bookshelves
from openlibrary.core.helpers import datestr
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.lending import add_ebook_access_availability, edition_or_work
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.i18n import ungettext
from openlibrary.plugins.upstream.mybooks import get_reading_states
from openlibrary.plugins.worksearch.results import SearchResultRow, build_search_result_row
from openlibrary.views.loanstats import (
    DEFAULT_TRENDING_SHELF_IDS,
    SINCE_DAYS,
    TRENDING_NOW_LIMIT,
    cached_get_most_logged_books,
    cached_get_trending_now,
)

if TYPE_CHECKING:
    from openlibrary.accounts.model import User

pages = APIRouter(route_class=SitePageRoute)


@pages.get("/trending")
def trending_index() -> RedirectResponse:
    return RedirectResponse("/trending/now", status_code=status.HTTP_303_SEE_OTHER)


@pages.get("/trending/{period}")
def trending_page(period: str, user: CurrentUserDep, page: Annotated[int, Query(ge=1)] = 1) -> SitePage:
    if period not in SINCE_DAYS:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    # The row needs the full account (print-disabled status), not the shell's summary of it.
    return SitePage(render_trending(period, page, get_current_user() if user else None), page=PageMeta(title=_("Trending Books")))


def render_trending(period: str, page: int, user: User | None) -> str:
    """The page body for `period`, which web.py's handler renders too while both servers serve the path."""
    periods = {
        "now": _("Now"),
        "daily": _("Today"),
        "weekly": _("This Week"),
        "monthly": _("This Month"),
        "yearly": _("This Year"),
        "forever": _("All Time"),
    }
    limit = TRENDING_NOW_LIMIT
    if period == "now":
        logged_books = cached_get_trending_now(limit=limit, page=page)
    else:
        logged_books = cached_get_most_logged_books(
            shelf_ids=DEFAULT_TRENDING_SHELF_IDS,
            since_days=SINCE_DAYS[period],
            limit=limit,
            page=page,
        )
    Bookshelves.add_solr_works(logged_books)
    # From Solr, so the page never waits on archive.org; load-availability.js checks borrowable copies in the browser.
    add_ebook_access_availability([edition_or_work(entry["work"]) for entry in logged_books if entry.get("work")])
    return render_jinja_template(
        "trending.html.jinja",
        period=period,
        periods=periods,
        page=page,
        rows=_rows(logged_books, period, periods, user),
    )


def _rows(logged_books: list[Any], period: str, periods: dict[str, str], user: User | None) -> list[SearchResultRow]:
    """One search-result row per logged book, newest first."""
    shelf_labels = {1: _("Want to Read"), 2: _("Currently Reading"), 3: _("Read"), 4: _("Stopped Reading")}
    entries = [entry for entry in logged_books if entry.get("work")]
    reading_states = get_reading_states(user, [entry["work"] for entry in entries])
    rows = []
    for seq_index, entry in enumerate(entries):
        work = entry["work"]
        if "bookshelf_id" in entry:
            extra = _(
                "Someone marked as %(shelf)s %(k_hours_ago)s",
                shelf=shelf_labels[entry["bookshelf_id"]],
                k_hours_ago=datestr(entry["created"]),
            )
        else:
            extra = ungettext(
                "Logged %(count)i time %(time_unit)s",
                "Logged %(count)i times %(time_unit)s",
                entry["cnt"],
                count=entry["cnt"],
                time_unit=periods[period],
            )
        rows.append(
            build_search_result_row(
                work,
                user=user,
                extra=extra,
                seq_index=seq_index,
                include_dropper=True,
                reading_states=reading_states,
            )
        )
    return rows
