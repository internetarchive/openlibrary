"""`/trending/{period}`: the books the community is logging, by period.

The page body is built here so web.py's handler and the FastAPI route render the
same page while both servers serve the path.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, Query, status
from fastapi.responses import RedirectResponse
from markupsafe import Markup
from pydantic import BaseModel, field_validator

from openlibrary.core.bookshelves import Bookshelves
from openlibrary.core.helpers import datestr
from openlibrary.core.jinja import render_jinja_template
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.i18n import ungettext
from openlibrary.plugins.upstream.mybooks import get_reading_states
from openlibrary.plugins.upstream.utils import render_macro
from openlibrary.views.loanstats import (
    DEFAULT_TRENDING_SHELF_IDS,
    SINCE_DAYS,
    TRENDING_NOW_LIMIT,
    cached_get_most_logged_books,
    cached_get_trending_now,
)

if TYPE_CHECKING:
    from openlibrary.accounts.model import User
    from openlibrary.core.shell.user import ShellUser

pages = APIRouter(route_class=SitePageRoute)


class TrendingQuery(BaseModel):
    """The page's query params. A page number the page can't use falls back to the first."""

    page: int = 1

    @field_validator("page", mode="before")
    @classmethod
    def first_page(cls, value: Any) -> int:
        try:
            return max(int(value), 1)
        except ValueError, TypeError:
            return 1


@pages.get("/trending")
@pages.get("/trending/")
def trending_index() -> RedirectResponse:
    return RedirectResponse("/trending/now", status_code=status.HTTP_303_SEE_OTHER)


def _trending_page(period: str) -> Callable[..., SitePage]:
    def page(form: Annotated[TrendingQuery, Query()], user: CurrentUserDep) -> SitePage:
        return SitePage(render_trending(period, form.page, user))

    page.__name__ = f"trending_{period}"
    return page


# A route per period, so an unknown one keeps falling through to web.py's notfound page.
for _period in SINCE_DAYS:
    pages.add_api_route(f"/trending/{_period}", _trending_page(_period), methods=["GET"])


def period_labels() -> dict[str, str]:
    """The period's label on the page's tab bar, keyed by its URL slug."""
    return {
        "now": _("Now"),
        "daily": _("Today"),
        "weekly": _("This Week"),
        "monthly": _("This Month"),
        "yearly": _("This Year"),
        "forever": _("All Time"),
    }


def render_trending(period: str, page: int, user: User | ShellUser | None) -> str:
    """The page body for `period`, which web.py's handler renders too while both servers serve the path."""
    periods = period_labels()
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
    return render_jinja_template(
        "trending.html.jinja",
        period=period,
        periods=periods,
        page=page,
        rows=_rows(logged_books, period, periods, user),
    )


def _rows(logged_books: list[Any], period: str, periods: dict[str, str], user: User | ShellUser | None) -> list[Markup]:
    """One rendered search-result row per logged book, newest first.

    `SearchResultsWork` is still Templetor (8 other callers, each with its own
    request state), so it renders through the same bridge as /search's full
    text band (`partials.render_fulltext_suggestion_row`). The row reads no
    request state itself: the reader's states and the row's `extra` line are
    passed in.
    """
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
        rendered = render_macro(
            "SearchResultsWork",
            (work,),
            extra=extra,
            availability=work.get("availability"),
            seq_index=seq_index,
            include_dropper=True,
            reading_states=reading_states,
            debug=False,
        )
        rows.append(Markup(str(rendered["__body__"])))
    return rows
