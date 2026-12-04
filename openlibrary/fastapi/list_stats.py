"""/stats/lists and /stats/series: how people make and fill lists and series, with the daily series behind their charts."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, replace
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from openlibrary.admin.numbers import LIST_GROWTH_DAYS
from openlibrary.core import cache
from openlibrary.core.admin import get_count_docs
from openlibrary.core.async_db import fetch_all
from openlibrary.core.helpers import commify
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.fastapi.stats import MAX_DAYS, _count_docs_by_day
from openlibrary.i18n import gettext as _
from openlibrary.utils.dateutil import HOUR_SECS

router = APIRouter()
pages = APIRouter(route_class=SitePageRoute)

WINDOW_DAYS = 28
TOP_ROWS = 10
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
    result = {name: [activity_count(doc, kind, name) for doc in day_docs] for name in ("created", "added", "removed")}
    for window in ("1d", "7d", "28d"):
        result[f"editors_{window}"] = [doc.get(f"{kind}_editors_{window}") for doc in day_docs]
        if kind == "list":
            result[f"new_editors_{window}"] = [doc.get(f"new_list_editors_{window}") for doc in day_docs]
    return result


def growth_series(docs: dict[str, dict], dates: list[str]) -> dict[str, Counts]:
    """How many lists made on each day grew. A day's count doc holds the growth of lists made `LIST_GROWTH_DAYS` + 1 days
    earlier, so it's read from the later doc to line up with the day they were made."""
    later = dt.timedelta(days=LIST_GROWTH_DAYS + 1)
    growth = [docs.get((dt.date.fromisoformat(day) + later).isoformat(), {}).get("list_growth") or {} for day in dates]
    return {f"growth_{name}": [g.get(name) for g in growth] for name in ("created", "two", "five")}


def _dates(days: int) -> list[str]:
    today = dt.date.today()
    return [(today - dt.timedelta(days=i)).isoformat() for i in reversed(range(days))]


# Plain defs: the count docs are read with blocking I/O, so these routes run in the threadpool.
@router.get("/stats/lists.json", response_model=ActivitySeries)
def lists_series(days: DaysParam = 90) -> ActivitySeries:
    """The counts behind /stats/lists as aligned daily series."""
    docs, dates = _count_docs_by_day(), _dates(days)
    return ActivitySeries(dates=dates, series=daily_series(docs, dates, "list") | growth_series(docs, dates))


@router.get("/stats/series.json", response_model=ActivitySeries)
def series_series(days: DaysParam = 90) -> ActivitySeries:
    """The counts behind /stats/series as aligned daily series."""
    docs, dates = _count_docs_by_day(), _dates(days)
    return ActivitySeries(dates=dates, series=daily_series(docs, dates, "series"))


@dataclass(frozen=True)
class Card:
    metric: str
    label: str
    note: str
    value: str
    detail: str = ""


@dataclass(frozen=True)
class Bar:
    label: str
    count: str
    share: str
    width: int  # percent of the largest bar


@dataclass(frozen=True)
class TopRow:
    """A row of the most active lists or largest series. `url` and `owner` are None when they'd name a person to someone
    who isn't a librarian: a member's list URL has their username in it."""

    name: str
    url: str | None
    owner: str | None
    count: int
    size: int | None = None
    people: int | None = None


@dataclass(frozen=True)
class StatsPage:
    cards: list[Card]
    kinds: list[Bar]
    sizes: list[Bar]
    median: str
    total: str
    works: str = "—"


def format_count(value: int | None) -> str:
    return "—" if value is None else commify(value)


def build_bars(counts: list[tuple[str, int]]) -> list[Bar]:
    total, peak = sum(n for _label, n in counts), max((n for _label, n in counts), default=0)
    if not total:
        return []
    return [Bar(label, commify(n), f"{n / total:.1%}", round(n / peak * 100)) for label, n in counts]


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


def build_lists_page(docs: list[dict], today: dt.date) -> StatsPage:
    editors, first_time = latest(docs, "list_editors_28d"), latest(docs, "new_list_editors_28d")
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
            Card(
                "added",
                _("Items added"),
                _("Books, authors and subjects put on a list, including the ones a list starts with."),
                format_count(added),
            ),
            Card("removed", _("Items removed"), _("Items taken off a list. Deleting a whole list isn't counted."), format_count(removed)),
            Card(
                "editors",
                _("People"),
                _("People who made or changed a list, and those doing it for the first time. Week and month views count each person once."),
                format_count(editors),
                detail=_("%(returning)s returning · %(first_time)s first-time", returning=commify(editors - first_time), first_time=commify(first_time))
                if editors is not None and first_time is not None
                else "",
            ),
        ],
        kinds=build_bars([(label, kinds.get(kind, 0)) for kind, label in kind_labels]),
        sizes=size_bars(sizes),
        median=format_count(sizes.get("median")),
        total=format_count(sizes.get("total")),
    )


def build_series_page(docs: list[dict], today: dt.date) -> StatsPage:
    created, added, removed = (window_total(docs, "series", name, today) for name in ("created", "added", "removed"))
    sizes = latest(docs, "series_sizes") or {}
    return StatsPage(
        cards=[
            Card("created", _("Series created"), _("New series, including any deleted since."), format_count(created)),
            Card("added", _("Works added"), _("Works put in a series."), format_count(added)),
            Card("removed", _("Works removed"), _("Works taken out of a series. Deleting or merging a work isn't counted."), format_count(removed)),
            Card(
                "editors",
                _("People"),
                _("People who changed a series, or which works are in one. Week and month views count each person once."),
                format_count(latest(docs, "series_editors_28d")),
            ),
        ],
        kinds=[],
        sizes=size_bars(sizes),
        median=format_count(sizes.get("median")),
        total=format_count(sizes.get("total")),
        works=format_count(sizes.get("works")),
    )


MOST_ACTIVE_LISTS = """
    WITH changes AS (
        SELECT c->>'key' AS key, count(*) AS count, count(DISTINCT t.author_id) AS people
        FROM transaction t
        CROSS JOIN jsonb_array_elements(t.changes::jsonb) c
        WHERE t.created >= %(since)s AND t.action IN ('create-list', 'edit-list-seeds') AND c->>'key' ~ %(list_key)s
        GROUP BY 1
    )
    SELECT changes.key, changes.count, changes.people, d.data::jsonb->>'name' AS name,
           CASE WHEN jsonb_typeof(d.data::jsonb->'seeds') = 'array' THEN jsonb_array_length(d.data::jsonb->'seeds') ELSE 0 END AS size
    FROM changes
    JOIN thing th ON th.key = changes.key AND th.type = (SELECT id FROM thing WHERE key = '/type/list')
    JOIN data d ON d.thing_id = th.id AND d.revision = th.latest_revision
    ORDER BY changes.count DESC, changes.key LIMIT %(limit)s
"""

LARGEST_SERIES = """
    SELECT th.key, count(DISTINCT r.thing_id) AS count, d.data::jsonb->>'name' AS name
    FROM work_ref r
    JOIN thing th ON th.id = r.value AND th.type = (SELECT id FROM thing WHERE key = '/type/series')
    JOIN data d ON d.thing_id = th.id AND d.revision = th.latest_revision
    WHERE r.key_id = (SELECT p.id FROM property p JOIN thing ty ON ty.id = p.type WHERE ty.key = '/type/work' AND p.name = 'series.series')
    GROUP BY th.key, d.data ORDER BY count(DISTINCT r.thing_id) DESC, th.key LIMIT %(limit)s
"""


@cache.memoize(engine="memcache", key="stats.most_active_lists", expires=HOUR_SECS)
async def get_most_active_lists() -> list[dict]:
    since = dt.datetime.now(dt.UTC).replace(tzinfo=None) - dt.timedelta(days=WINDOW_DAYS)
    return await fetch_all(MOST_ACTIVE_LISTS, {"since": since, "list_key": "^(/people/[^/]+)?/lists/OL[0-9]+L$", "limit": TOP_ROWS})


@cache.memoize(engine="memcache", key="stats.largest_series", expires=HOUR_SECS)
async def get_largest_series() -> list[dict]:
    return await fetch_all(LARGEST_SERIES, {"limit": TOP_ROWS})


def list_rows(rows: list[dict], *, show_people: bool) -> list[TopRow]:
    result = []
    for row in rows:
        username = row["key"].split("/")[2] if row["key"].startswith("/people/") else None
        top = TopRow(row["name"] or _("Untitled"), row["key"], username, row["count"], row["size"], row["people"])
        result.append(top if show_people or not username else replace(top, url=None, owner=None))
    return result


def _docs() -> list[dict]:
    return get_count_docs(WINDOW_DAYS)


# A plain def, so FastAPI reads the docs in a worker thread.
DocsDep = Annotated[list[dict], Depends(_docs)]


@pages.get("/stats/lists")
async def list_stats(docs: DocsDep, user: CurrentUserDep) -> SitePage:
    show_people = bool(user and user.is_librarian)
    rows = list_rows(await get_most_active_lists(), show_people=show_people)
    body = render_jinja_template(
        "stats/lists.html.jinja", page=build_lists_page(docs, dt.date.today()), rows=rows, show_people=show_people, growth_days=LIST_GROWTH_DAYS
    )
    return SitePage(body, page=PageMeta(title=_("List Stats"), cssfile="admin"))


@pages.get("/stats/series")
async def series_stats(docs: DocsDep) -> SitePage:
    rows = [TopRow(row["name"] or _("Untitled"), row["key"], None, row["count"]) for row in await get_largest_series()]
    body = render_jinja_template("stats/series.html.jinja", page=build_series_page(docs, dt.date.today()), rows=rows)
    return SitePage(body, page=PageMeta(title=_("Series Stats"), cssfile="admin"))
