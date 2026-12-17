"""`/trending/{period}`: the books the community is logging.

Four tabs share the path: Rising (Solr's trending score), Breakouts and the Most Shelved periods (ranked charts),
and Live (the stream of shelvings). The page body is built here so web.py's handler and the FastAPI route render
the same page while both servers serve the path.
"""

from __future__ import annotations

from math import ceil
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import RedirectResponse
from markupsafe import Markup

from openlibrary.accounts import get_current_user
from openlibrary.core.bookshelves import Bookshelves
from openlibrary.core.helpers import datestr
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.i18n import ungettext
from openlibrary.plugins.upstream.mybooks import get_reading_states
from openlibrary.plugins.worksearch.results import SearchResultRow, build_search_result_row
from openlibrary.views.loanstats import (
    CHART_PERIODS,
    TRENDING_LIST_SIZE,
    TRENDING_NOW_LIMIT,
    TRENDING_VIEWS,
    ChartEntry,
    cached_get_trending_now,
    cached_rising_work_ids,
    chart_for,
)

if TYPE_CHECKING:
    from openlibrary.accounts.model import User

pages = APIRouter(route_class=SitePageRoute)


@pages.get("/trending")
def trending_index() -> RedirectResponse:
    return RedirectResponse("/trending/rising", status_code=status.HTTP_303_SEE_OTHER)


@pages.get("/trending/{period}")
def trending_page(period: str, user: CurrentUserDep, page: Annotated[int, Query(ge=1)] = 1) -> SitePage:
    if period not in TRENDING_VIEWS:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    # The row needs the full account (print-disabled status), not the shell's summary of it.
    body = render_trending(period, page, get_current_user() if user else None)
    return SitePage(body, page=PageMeta(cssfile="trending"))


def render_trending(period: str, page: int, user: User | None) -> str:
    """The page body for `period`, which web.py's handler renders too while both servers serve the path."""
    logged_books, total_pages = _logged_books(period, page)
    Bookshelves.add_solr_works(logged_books)
    periods = {
        "daily": _("Today"),
        "weekly": _("This Week"),
        "monthly": _("This Month"),
        "yearly": _("This Year"),
        "forever": _("All Time"),
    }
    return render_jinja_template(
        "trending.html.jinja",
        period=period,
        periods=periods,
        page=page,
        total_pages=total_pages,
        rows=_rows(logged_books, period, periods, page, user),
    )


def _logged_books(period: str, page: int) -> tuple[list[Any], int]:
    """One page of `period`'s entries, and how many pages it has."""
    limit = TRENDING_NOW_LIMIT
    if period == "now":
        return cached_get_trending_now(limit=limit, page=page), TRENDING_LIST_SIZE // limit
    if period == "rising":
        return cached_rising_work_ids(limit, page), TRENDING_LIST_SIZE // limit
    chart = chart_for(period)
    return chart[(page - 1) * limit : page * limit], ceil(len(chart) / limit)


def _rows(logged_books: list[Any], period: str, periods: dict[str, str], page: int, user: User | None) -> list[SearchResultRow]:
    """One search-result row per entry that still has a work, in the tab's order."""
    shelf_labels = {1: _("Want to Read"), 2: _("Currently Reading"), 3: _("Read"), 4: _("Stopped Reading")}
    entries = [entry for entry in logged_books if entry.get("work")]
    reading_states = get_reading_states(user, [entry["work"] for entry in entries])
    rows = []
    for seq_index, entry in enumerate(entries):
        extra = None
        rank = None
        if "bookshelf_id" in entry:
            extra = _(
                "Someone marked as %(shelf)s %(k_hours_ago)s",
                shelf=shelf_labels[entry["bookshelf_id"]],
                k_hours_ago=datestr(entry["created"]),
            )
        elif "rank" in entry:
            rank = entry["rank"]
            extra = _chart_line(entry, period, periods)
        else:
            # Rising carries no rank of its own: it's the position on the page.
            rank = (page - 1) * TRENDING_NOW_LIMIT + seq_index + 1
        rows.append(
            build_search_result_row(
                entry["work"],
                user=user,
                extra=extra,
                seq_index=seq_index,
                include_dropper=True,
                reading_states=reading_states,
                rank=rank,
                show_details=False,
            )
        )
    return rows


def _chart_line(entry: ChartEntry, period: str, periods: dict[str, str]) -> Markup:
    """A charted book's move since the previous period, its count, and its streak on the list."""
    # Breakouts is the weekly chart, so its rows read in weeks.
    chart_period = period if period in CHART_PERIODS else "weekly"
    count = ungettext(
        "Logged %(count)i time %(time_unit)s",
        "Logged %(count)i times %(time_unit)s",
        entry["cnt"],
        count=entry["cnt"],
        time_unit=periods[chart_period],
    )
    html = render_jinja_template(
        "trending_chart_line.html.jinja",
        count=count,
        delta=entry["delta"],
        streak=_streak(entry["streak"], chart_period),
        # All-time has no previous period to move against.
        show_move=chart_period != "forever",
    )
    return Markup(html)


def _streak(n: int, chart_period: str) -> str:
    """How many periods in a row (`n`) a book has been on the list, or "" when this is its first."""
    if n < 2:
        return ""
    match chart_period:
        case "daily":
            return ungettext("%(count)d day on the list", "%(count)d days on the list", n, count=n)
        case "weekly":
            return ungettext("%(count)d week on the list", "%(count)d weeks on the list", n, count=n)
        case "monthly":
            return ungettext("%(count)d month on the list", "%(count)d months on the list", n, count=n)
        case "yearly":
            return ungettext("%(count)d year on the list", "%(count)d years on the list", n, count=n)
    return ""
