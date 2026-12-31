"""/stats/lists and /stats/series: how people make and fill lists and series, with the daily series behind their charts."""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, field
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from openlibrary.admin.numbers import LARGEST_SERIES, LIST_GROWTH_DAYS, MOST_ACTIVE_LISTS
from openlibrary.core.helpers import commify, format_decimal, format_percent
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.nonblocking import nonblocking
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.fastapi.stats import MAX_DAYS, _count_docs_by_day
from openlibrary.i18n import gettext as _
from openlibrary.utils.request_context import site

logger = logging.getLogger("openlibrary.stats")

router = APIRouter()
pages = APIRouter(route_class=SitePageRoute)

WINDOW_DAYS = 28
Counts = list[int | None]


class ActivitySeries(BaseModel):
    dates: list[str]
    """One ISO date per calendar day, oldest first, ending today, which is still being gathered. Every list below lines up with it."""
    series: dict[str, Counts]
    """Daily counts; None on a day without one. Keys ending `_7d` and `_28d` are rolling windows ending that day."""


DaysParam = Annotated[int, Query(gt=0, le=MAX_DAYS, description="How many days up to today.")]


def activity_count(doc: dict, kind: str, name: str) -> int | None:
    """One figure from a count doc's `{kind}_activity`: a number, or kinds of item to add up. None if the day has none."""
    if (activity := doc.get(f"{kind}_activity")) is None:
        return None
    value = activity.get(name, 0)
    return sum(value.values()) if isinstance(value, dict) else value


def daily_series(docs: dict[str, dict], dates: list[str], kind: str) -> dict[str, Counts]:
    day_docs = [docs.get(day, {}) for day in dates]
    series = {name: [activity_count(doc, kind, name) for doc in day_docs] for name in ("created", "added", "removed", "people")}
    if kind == "list":
        series |= {f"people_{window}": [doc.get(f"list_editors_{window}") for doc in day_docs] for window in ("7d", "28d")}
    return series


def growth_series(docs: dict[str, dict], dates: list[str]) -> dict[str, Counts]:
    """How many lists made on each day grew. A day's count doc holds the growth of lists made `LIST_GROWTH_DAYS` + 1 days
    earlier, so it's read from the later doc to line up with the day they were made."""
    later = dt.timedelta(days=LIST_GROWTH_DAYS + 1)
    growth = [docs.get((dt.date.fromisoformat(day) + later).isoformat(), {}).get("list_growth") or {} for day in dates]
    return {f"growth_{name}": [g.get(name) for g in growth] for name in ("created", "two", "five")}


def _dates(days: int, today: dt.date | None = None) -> list[str]:
    today = today or dt.date.today()
    return [(today - dt.timedelta(days=i)).isoformat() for i in reversed(range(days))]


@nonblocking
@router.get("/stats/lists.json", response_model=ActivitySeries)
async def lists_series(days: DaysParam = 90) -> ActivitySeries:
    """The counts behind /stats/lists as aligned daily series."""
    docs, dates = await _count_docs_by_day(), _dates(days)
    return ActivitySeries(dates=dates, series=daily_series(docs, dates, "list") | growth_series(docs, dates))


@nonblocking
@router.get("/stats/series.json", response_model=ActivitySeries)
async def series_series(days: DaysParam = 90) -> ActivitySeries:
    """The counts behind /stats/series as aligned daily series."""
    docs, dates = await _count_docs_by_day(), _dates(days)
    return ActivitySeries(dates=dates, series=daily_series(docs, dates, "series"))


@dataclass(frozen=True)
class Part:
    "One layer of a card's stacked chart."

    key: str
    """Its daily series in the page's JSON."""
    label: str
    color: str
    """A CSS colour, such as `var(--token)`."""


@dataclass(frozen=True)
class Card:
    metric: str
    label: str
    note: str
    value: str
    parts: list[Part] = field(default_factory=list)
    """The layers its chart is stacked from, bottom up; none for a plain bar."""


@dataclass(frozen=True)
class Bar:
    label: str
    count: str
    share: str
    width: int  # percent of the largest bar


@dataclass(frozen=True)
class StatsPage:
    cards: list[Card]
    sizes: list[Bar]
    median: str
    total: str
    kinds: list[Bar] = field(default_factory=list)
    works: str = "\u2014"


@dataclass(frozen=True)
class TopRow:
    "A row of the most active lists or largest series."

    name: str
    url: str
    count: int
    owner: str | None = None


def format_count(value: int | None) -> str:
    return "—" if value is None else commify(value)


def build_bars(counts: list[tuple[str, int]]) -> list[Bar]:
    total, peak = sum(n for _label, n in counts), max((n for _label, n in counts), default=0)
    if not total:
        return []
    return [Bar(label, commify(n), format_percent(n / total), round(n / peak * 100)) for label, n in counts]


def window_total(docs: list[dict], kind: str, name: str, today: dt.date) -> int | None:
    "A figure added up over the trailing window, None unless every day has it: a partial sum would read as a drop."
    by_key = {doc["_key"]: doc for doc in docs}
    days = [(today - dt.timedelta(days=i)).strftime("counts-%Y-%m-%d") for i in range(WINDOW_DAYS)]
    values = [activity_count(by_key.get(day, {}), kind, name) for day in days]
    return None if any(v is None for v in values) else sum(v or 0 for v in values)


def latest(docs: list[dict], key: str) -> Any:
    "The newest value of `key`, None if no doc has it."
    return next((doc[key] for doc in reversed(docs) if key in doc), None)


def size_bars(sizes: dict) -> list[Bar]:
    labels = [
        ("empty", _("Empty")),
        ("one", "1"),
        ("to_5", "2\u20135"),
        ("to_20", "6\u201320"),
        ("to_100", "21\u2013100"),
        ("over_100", _("More than 100")),
    ]
    return build_bars([(label, sizes.get(key) or 0) for key, label in labels])


def top_rows(counts: list, type_key: str, limit: int) -> list[TopRow]:
    """`[key, count]` pairs as rows with today's names, leaving out any record deleted since. No rows if the names can't be
    read: the table is an extra, and the rest of the page doesn't need them."""
    try:
        things = {thing.key: thing for thing in site.get().get_many([key for key, _count in counts])} if counts else {}
    except Exception:
        logger.exception("Couldn't read the names for a stats table")
        return []
    rows = []
    for key, count in counts:
        if (thing := things.get(key)) and thing.type.key == type_key:
            owner = key.split("/")[2] if key.startswith("/people/") else None
            # Works have a title; lists and series a name.
            name = getattr(thing, "title", None) or thing.name
            rows.append(TopRow(str(name or "") or _("Untitled"), key, count, owner))
    return rows[:limit]


def build_lists_page(docs: list[dict], today: dt.date) -> StatsPage:
    created, added, removed = (window_total(docs, "list", name, today) for name in ("created", "added", "removed"))
    kinds: dict[str, int] = {}
    for doc in docs:
        for kind, count in ((doc.get("list_activity") or {}).get("added") or {}).items():
            kinds[kind] = kinds.get(kind, 0) + count
    sizes = latest(docs, "list_sizes") or {}
    kind_labels = [("edition", _("Editions")), ("work", _("Works")), ("author", _("Authors")), ("subject", _("Subjects"))]
    return StatsPage(
        cards=[
            Card("created", _("Lists created"), _("New lists, including any deleted since."), format_count(created)),
            Card("added", _("Items added"), _("Books, authors and subjects put on a list, including the ones a list starts with."), format_count(added)),
            Card("removed", _("Items removed"), _("Items taken off a list. Deleting a whole list isn't counted."), format_count(removed)),
            Card(
                "people",
                _("People"),
                _("People who made or changed a list. Week and month views count each person once."),
                format_count(latest(docs, "list_editors_28d")),
            ),
        ],
        sizes=size_bars(sizes),
        median=format_count(sizes.get("median")),
        total=format_count(latest(docs, "total_lists")),
        kinds=build_bars([(label, kinds.get(kind, 0)) for kind, label in kind_labels]),
    )


def build_series_page(docs: list[dict], today: dt.date) -> StatsPage:
    created, added, removed = (window_total(docs, "series", name, today) for name in ("created", "added", "removed"))
    people = window_total(docs, "series", "people", today)
    sizes = latest(docs, "series_sizes") or {}
    return StatsPage(
        cards=[
            Card("created", _("Series created"), _("New series, including any deleted since."), format_count(created)),
            Card("added", _("Works added"), _("Works put in a series."), format_count(added)),
            Card("removed", _("Works removed"), _("Works taken out of a series. Deleting or merging a work isn't counted."), format_count(removed)),
            Card(
                "people",
                _("People per day"),
                _("People who changed a series, or which works are in one. Week and month views show the daily average."),
                "\u2014" if people is None else format_decimal(people / WINDOW_DAYS),
            ),
        ],
        sizes=size_bars(sizes),
        median=format_count(sizes.get("median")),
        total=format_count(latest(docs, "total_series")),
        works=format_count(sizes.get("works")),
    )


@dataclass(frozen=True)
class StatsWindow:
    today: dt.date
    docs: list[dict]


async def _recent_count_docs() -> StatsWindow:
    today = dt.date.today()
    docs = await _count_docs_by_day()
    return StatsWindow(today, [docs[day] for day in _dates(WINDOW_DAYS, today) if day in docs])


StatsWindowDep = Annotated[StatsWindow, Depends(_recent_count_docs)]


# The dependency awaits the counts on the serving loop. The pages render and look up titles in a worker thread.
@pages.get("/stats/lists")
def list_stats(user: CurrentUserDep, window: StatsWindowDep) -> SitePage:
    # Librarians only: list titles are written by members, and a member's list URL holds their username.
    show_lists = bool(user and user.is_librarian)
    rows = top_rows(latest(window.docs, "most_active_lists") or [], "/type/list", MOST_ACTIVE_LISTS) if show_lists else []
    page = build_lists_page(window.docs, window.today)
    body = render_jinja_template("stats/lists.html.jinja", page=page, rows=rows, show_lists=show_lists, growth_days=LIST_GROWTH_DAYS)
    return SitePage(body, page=PageMeta(title=_("List Stats"), cssfile="admin", robots="noindex"))


@pages.get("/stats/series")
def series_stats(window: StatsWindowDep) -> SitePage:
    rows = top_rows((latest(window.docs, "series_sizes") or {}).get("largest") or [], "/type/series", LARGEST_SERIES)
    body = render_jinja_template("stats/series.html.jinja", page=build_series_page(window.docs, window.today), rows=rows)
    return SitePage(body, page=PageMeta(title=_("Series Stats"), cssfile="admin", robots="noindex"))
