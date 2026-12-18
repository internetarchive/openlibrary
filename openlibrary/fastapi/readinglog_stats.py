"""/stats/readinglog: how people shelve and rate books, with the daily series behind its charts."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from fastapi import APIRouter

from openlibrary.admin.numbers import READING_LOG_TOP, READING_LOG_TOP_DAYS, SHELVES, STARS
from openlibrary.core.admin import get_count_docs
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.list_stats import (
    WINDOW_DAYS,
    ActivitySeries,
    Bar,
    Card,
    Counts,
    DaysParam,
    Part,
    TopRow,
    _dates,
    activity_count,
    build_bars,
    format_count,
    latest,
    top_rows,
    window_total,
)
from openlibrary.fastapi.shared.nonblocking import nonblocking
from openlibrary.fastapi.shared.site_page import SitePage, SitePageRoute
from openlibrary.fastapi.stats import _count_docs_by_day
from openlibrary.i18n import gettext as _

router = APIRouter()
pages = APIRouter(route_class=SitePageRoute)


def shelf_labels() -> dict[str, str]:
    return {
        "want_to_read": _("Want to Read"),
        "currently_reading": _("Currently Reading"),
        "already_read": _("Already Read"),
        "stopped_reading": _("Stopped Reading"),
    }


def star_labels() -> dict[str, str]:
    return {star: f"{star}\u2605" for star in STARS}


def readinglog_series(docs: dict[str, dict], dates: list[str]) -> dict[str, Counts]:
    """Shelvings and ratings, in all and by shelf or star, people, and each shelf's net change. A day's net change is the
    next day's opening totals less its own, so today has none yet."""
    day_docs = [docs.get(day, {}) for day in dates]
    series: dict[str, Counts] = {}
    for group, names in (("shelved", SHELVES.values()), ("rated", STARS)):
        series[group] = [activity_count(doc, "readinglog", group) for doc in day_docs]
        for name in names:
            series[f"{group}_{name}"] = [None if (a := doc.get("readinglog_activity")) is None else a[group].get(name, 0) for doc in day_docs]
    series["people"] = [activity_count(doc, "readinglog", "people") for doc in day_docs]
    for window in ("7d", "28d"):
        series[f"people_{window}"] = [doc.get(f"readinglog_people_{window}") for doc in day_docs]
    opening = [(doc.get("readinglog_totals") or {}).get("shelves") for doc in day_docs]
    following = [(docs.get((dt.date.fromisoformat(day) + dt.timedelta(days=1)).isoformat(), {}).get("readinglog_totals") or {}).get("shelves") for day in dates]
    for name in SHELVES.values():
        series[f"net_{name}"] = [after[name] - before[name] if before and after else None for before, after in zip(opening, following)]
    return series


@nonblocking
@router.get("/stats/readinglog.json", response_model=ActivitySeries)
async def readinglog_json(days: DaysParam = 90) -> ActivitySeries:
    """The counts behind /stats/readinglog as aligned daily series."""
    docs, dates = await _count_docs_by_day(), _dates(days)
    return ActivitySeries(dates=dates, series=readinglog_series(docs, dates))


@dataclass(frozen=True)
class ReadingLogPage:
    cards: list[Card]
    shelves: list[Bar]
    stars: list[Bar]
    readers: str
    raters: str
    ratings: str
    average: str
    top: dict[str, list[TopRow]]


def build_readinglog_page(docs: list[dict], today: dt.date) -> ReadingLogPage:
    shelved, rated = (window_total(docs, "readinglog", name, today) for name in ("shelved", "rated"))
    totals = latest(docs, "readinglog_totals") or {}
    shelves, stars = totals.get("shelves") or {}, totals.get("stars") or {}
    ratings = sum(stars.get(star, 0) for star in STARS)
    average = sum(int(star) * stars.get(star, 0) for star in STARS) / ratings if ratings else None
    top = latest(docs, "readinglog_top") or {}
    return ReadingLogPage(
        cards=[
            Card(
                "shelved",
                _("Books shelved"),
                _("Books put on a reading log shelf, by the shelf they're on now. Books taken off a shelf since aren't counted."),
                format_count(shelved),
                parts=[Part(f"shelved_{name}", label, f"var(--color-stats-shelf-{name.replace('_', '-')})") for name, label in shelf_labels().items()],
            ),
            Card(
                "rated",
                _("Star ratings"),
                _("Books given a star rating, by the rating they have now. Ratings cleared since aren't counted."),
                format_count(rated),
                parts=[Part(f"rated_{star}", label, f"var(--color-stats-star-{star})") for star, label in star_labels().items()],
            ),
            Card(
                "people",
                _("People"),
                _("People who shelved or rated a book. Week and month views count each person once."),
                format_count(latest(docs, "readinglog_people_28d")),
            ),
        ],
        shelves=build_bars([(label, shelves.get(name, 0)) for name, label in shelf_labels().items()]),
        stars=build_bars([(label, stars.get(star, 0)) for star, label in reversed(star_labels().items())]),
        readers=format_count(totals.get("readers")),
        raters=format_count(totals.get("raters")),
        ratings=format_count(ratings if totals else None),
        average="—" if average is None else f"{average:.2f}",
        top={name: top_rows(top.get(name) or [], "/type/work", READING_LOG_TOP) for name in ("want_to_read", "already_read", "rated")},
    )


@pages.get("/stats/readinglog")
def readinglog_stats() -> SitePage:
    docs = get_count_docs(WINDOW_DAYS)
    page = build_readinglog_page(docs, dt.datetime.now(dt.UTC).date())
    body = render_jinja_template("stats/readinglog.html.jinja", page=page, top_days=READING_LOG_TOP_DAYS)
    return SitePage(body, page=PageMeta(title=_("Reading Log Stats"), cssfile="admin", robots="noindex"))
