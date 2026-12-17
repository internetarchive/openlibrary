"""Loan Stats"""

import contextlib
import datetime as dt
from collections.abc import Iterable
from typing import TypedDict
from urllib.parse import urlencode

import web

from infogami.utils import delegate

from .. import app
from ..contribute import initiatives
from ..contribute.field_guides import get_field_guides
from ..core import cache
from ..core.admin import get_count_docs, initiative_counts, rolling_counts
from ..core.booknotes import Booknotes
from ..core.bookshelves import Bookshelves
from ..core.follows import PubSub
from ..core.helpers import commify
from ..core.observations import Observations
from ..core.ratings import Ratings
from ..core.yearly_reading_goals import YearlyReadingGoals
from ..i18n import gettext as _
from ..i18n import ungettext
from ..plugins.admin.code import get_counts
from ..plugins.worksearch.code import work_search_async
from ..utils import dateutil
from ..utils.async_utils import async_bridge
from ..utils.request_context import set_context_from_legacy_web_py

LENDING_TYPES = "(libraries|regions|countries|collections|subjects|format)"


SINCE_DAYS: dict[str, int | None] = {
    "now": 0,
    "daily": 1,
    "weekly": 7,
    "monthly": 30,
    "yearly": 365,
    "forever": None,
}


@cache.memoize("valkey", "stats.reading_log_summary", expires=dateutil.HOUR_SECS)
def reading_log_summary():
    # enable to work w/ cached
    if "env" not in web.ctx:
        delegate.fakeload()
        set_context_from_legacy_web_py()

    stats = Bookshelves.summary()
    stats.update(YearlyReadingGoals.summary_sync())
    stats.update(Ratings.summary_sync())
    stats.update(Observations.summary_sync())
    stats.update(Booknotes.summary_sync())
    stats.update(PubSub.summary_sync())
    return stats


DEFAULT_TRENDING_SHELF_IDS = [
    Bookshelves.PRESET_BOOKSHELVES["Want to Read"],
    Bookshelves.PRESET_BOOKSHELVES["Currently Reading"],
    Bookshelves.PRESET_BOOKSHELVES["Already Read"],
]
TRENDING_NOW_LIMIT = 20
TRENDING_NOW_CACHE_SECS = 10


@cache.memoize(
    "valkey",
    key=lambda limit=TRENDING_NOW_LIMIT, page=1: cache.build_cache_key("stats.trending_now", limit=int(limit), page=int(page)),
    expires=TRENDING_NOW_CACHE_SECS,
)
def _cached_get_trending_now(limit: int = TRENDING_NOW_LIMIT, page: int = 1) -> list[dict]:
    rows = Bookshelves.get_recently_logged_books(shelf_ids=DEFAULT_TRENDING_SHELF_IDS, limit=limit, page=page)
    result = []
    for row in rows:
        d = dict(row)
        if isinstance(d.get("created"), dt.date):
            d["created"] = d["created"].isoformat()
        if isinstance(d.get("updated"), dt.date):
            d["updated"] = d["updated"].isoformat()
        result.append(d)
    return result


def cached_get_trending_now(limit: int = TRENDING_NOW_LIMIT, page: int = 1) -> list[web.storage]:
    items = _cached_get_trending_now(limit=limit, page=page)
    result = []
    for item in items:
        d = web.storage(item)
        if isinstance(d.get("created"), str):
            with contextlib.suppress(ValueError):
                d["created"] = dt.datetime.fromisoformat(d["created"])
        if isinstance(d.get("updated"), str):
            with contextlib.suppress(ValueError):
                d["updated"] = dt.datetime.fromisoformat(d["updated"])
        result.append(d)
    return result


async def get_trending_books(
    since_days=1,
    since_hours=0,
    limit=18,
    page=1,
    sort_by_count=True,
    minimum=0,
    fields: Iterable[str] | None = None,
):
    logged_books = (
        cached_get_trending_now(limit=limit, page=page)
        if (since_days == 0 and since_hours == 0)
        else Bookshelves.most_logged_books(
            shelf_ids=DEFAULT_TRENDING_SHELF_IDS,
            since=dateutil.todays_date_minus(days=since_days, hours=since_hours),
            limit=limit,
            page=page,
            sort_by_count=sort_by_count,
            minimum=minimum,
        )
    )
    await Bookshelves.add_solr_works_async(logged_books, fields=fields)

    return [book["work"] for book in logged_books if book.get("work")]


# The chart is the top 200 of a period: ten pages of twenty. A book's "weeks on list" is its streak
# of consecutive periods in that top 200, so each period looks back `blocks` periods to count it.
TRENDING_LIST_SIZE = 200
CHART_PERIODS: dict[str, tuple[int | None, int]] = {
    "daily": (dateutil.DAY_SECS, 30),
    "weekly": (dateutil.WEEK_SECS, 52),
    "monthly": (30 * dateutil.DAY_SECS, 24),
    "yearly": (365 * dateutil.DAY_SECS, 10),
    "forever": (None, 1),
}
# The pages under /trending. Breakouts is another view of the weekly chart; rising (Solr's z-score)
# and now (the live stream) aren't charts.
TRENDING_VIEWS = ("rising", "breakouts", *CHART_PERIODS, "now")


class ChartEntry(TypedDict):
    work_id: int
    rank: int
    cnt: int
    delta: int | None
    """Places climbed since the previous period, negative for a fall; None when new to the list."""
    streak: int
    """Consecutive periods on the list, counting this one."""


def build_chart(rows: Iterable[dict]) -> list[ChartEntry]:
    """Rank the current block of ``Bookshelves.period_rankings`` rows, with each book's move and streak."""
    by_block: dict[int, dict[int, dict]] = {}
    for row in rows:
        by_block.setdefault(row["block"], {})[row["work_id"]] = row
    previous = by_block.get(1, {})
    chart: list[ChartEntry] = []
    for work_id, row in sorted(by_block.get(0, {}).items(), key=lambda item: item[1]["rank"]):
        streak = 1
        while work_id in by_block.get(streak, {}):
            streak += 1
        prev = previous.get(work_id)
        chart.append({"work_id": work_id, "rank": row["rank"], "cnt": row["cnt"], "delta": prev["rank"] - row["rank"] if prev else None, "streak": streak})
    return chart


@cache.memoize(
    "valkey",
    key=lambda period: cache.build_cache_key("stats.trending_chart", period=period),
    expires=dateutil.HOUR_SECS,
)
def cached_chart(period: str) -> list[ChartEntry]:
    period_secs, blocks = CHART_PERIODS[period]
    # `created` is a naive UTC timestamp.
    now = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    rows = async_bridge.run(Bookshelves.period_rankings(DEFAULT_TRENDING_SHELF_IDS, period_secs, blocks, TRENDING_LIST_SIZE, now))
    return build_chart(rows)


def chart_for(mode: str) -> list[ChartEntry]:
    if mode == "breakouts":
        # This week without the all-time favourites, so the perennials don't own every list.
        perennial = {entry["work_id"] for entry in cached_chart("forever")}
        return [entry for entry in cached_chart("weekly") if entry["work_id"] not in perennial]
    return cached_chart(mode)


async def rising_work_ids(limit: int, page: int) -> list[dict]:
    """Works by Solr's trending z-score: unusual attention in the last day against the book's own past week."""
    results = await work_search_async({"q": "*:*"}, sort="trending", page=page, limit=limit, fields="key", facet=False, request_label="TRENDING_PAGE")
    return [{"work_id": int(doc["key"].split("/OL")[1][:-1])} for doc in results.get("docs", []) if doc.get("key", "").endswith("W")]


@cache.memoize(
    "valkey",
    key=lambda limit, page: cache.build_cache_key("stats.trending_rising", limit=int(limit), page=int(page)),
    expires=dateutil.MINUTE_SECS * 10,
)
def cached_rising_work_ids(limit: int, page: int) -> list[dict]:
    return async_bridge.run(rising_work_ids(limit, page))


class stats(app.view):
    path = "/stats"

    def GET(self):
        counts = get_counts()
        counts.reading_log = reading_log_summary()
        return app.render_template("admin/index", counts)


class lending_stats(app.view):
    path = "/stats/lending(?:/%s/(.+))?" % LENDING_TYPES

    def GET(self, key, value):
        raise web.seeother("/")


class activity_stream(app.view):
    path = "/trending(/?.*)"

    def GET(self, mode=""):
        i = web.input(page=1)
        page = int(i.page or 1)
        if not mode:
            raise web.seeother("/trending/rising")
        mode = mode[1:]  # remove slash
        if mode not in TRENDING_VIEWS:
            raise web.notfound()
        # Local import: the FastAPI module builds the same body from the same data.
        from openlibrary.accounts import get_current_user  # noqa: PLC0415
        from openlibrary.fastapi.trending import render_trending  # noqa: PLC0415

        delegate.context.setdefault("cssfile", "trending")
        return web.template.TemplateResult(__body__=render_trending(mode, page, get_current_user()))


def format_count(value: int | None) -> str:
    return "—" if value is None else commify(value)


def latest(counts: dict, key: str) -> int | None:
    "A rolling count's latest value, None if the stats script hasn't written it."
    return (counts.get(key) or {}).get("latest")


def card(metric: str, label: str, note: str, value: str, detail: str = "", split: dict | None = None) -> dict:
    "One metric card. `metric` is the main chart's name for it, and `note` says what one of its bars counts."
    return {"metric": metric, "label": label, "note": note, "value": value, "detail": detail, "split": split}


def share(part: float | None, whole: float | None) -> str | None:
    return f"{part / whole:.1%}" if part is not None and whole else None


def window_sum(docs: list[dict], key: str, days: list[str]) -> int | None:
    "`key` added up over `days` (count doc keys), None unless every one of them has it: a partial sum would read as a drop."
    by_key = {d["_key"]: d for d in docs}
    values: list[int | None] = [by_key.get(day, {}).get(key) for day in days]
    return None if any(v is None for v in values) else sum(v or 0 for v in values)


def day_keys(end: dt.date, days: int = 28) -> list[str]:
    return [(end - dt.timedelta(days=i)).strftime("counts-%Y-%m-%d") for i in range(days)]


def build_editing_cards(counts: dict, docs: list[dict], today: dt.date) -> list[dict]:
    "The All editing cards, each on the trailing 28 days."
    editors, first_time = latest(counts, "book_editors_28d"), latest(counts, "new_book_editors_28d")
    edits = window_sum(docs, "book_edits", day_keys(today))
    tasks_saves, tasks_editors = latest(counts, "tasks_saves_28d"), latest(counts, "tasks_editors_28d")
    split = None
    if editors and first_time is not None:
        split = {
            "returning": commify(editors - first_time),
            "first_time": commify(first_time),
            "first_time_width": round(first_time / editors * 100, 1),
        }
    return [
        card(
            "edits",
            _("Edits"),
            _("Changes people, not bots, saved to editions and works, from the Tasks page or anywhere else."),
            format_count(edits),
            detail=_("≈ %(count)s per editor", count=commify(round(edits / editors))) if edits and editors else "",
        ),
        card(
            "editors",
            _("Editors"),
            _("People who changed an edition or work, and those whose first such change ever it was. Week and month views count each person once."),
            format_count(editors),
            split=split,
        ),
        card(
            "new_editors",
            _("New editors"),
            _("People whose first change ever to an edition or work falls in the period, wherever they made it."),
            format_count(first_time),
            detail=_("%(share)s of editors", share=share(first_time, editors)) if share(first_time, editors) else "",
        ),
        card(
            "tasks_share",
            _("Through Tasks"),
            _("The share of edits saved through Tasks, on a Tasks page or in the drawer on a book's page."),
            share(tasks_saves, edits) or "—",
            # "of edits" belongs to the value, so it shows only with one.
            detail=_("of edits · %(share)s of editors", share=share(tasks_editors, editors))
            if share(tasks_saves, edits) and share(tasks_editors, editors)
            else "",
        ),
    ]


def build_doors() -> list[dict]:
    "The ways into Tasks the Through Tasks view can narrow to; `all` adds them up."
    return [
        {"value": "all", "label": _("Both")},
        {"value": "tasks_page", "label": _("Tasks page")},
        {"value": "book_page", "label": _("Book page")},
    ]


def less(whole: int | None, part: int | None) -> int | None:
    "`whole` less `part`, where a missing `part` is none: a door that didn't exist yet saved nothing."
    return None if whole is None else max(0, whole - (part or 0))


def sum_gathered(docs: list[dict], key: str, days: list[str]) -> int | None:
    "`key` added up over the `days` that have it, None if none do: for counts that began after the earliest of them."
    values = [d[key] for d in docs if d["_key"] in days and d.get(key) is not None]
    return sum(values) if values else None


def build_tasks_stats_cards(counts: dict, docs: list[dict], edits: int | None, today: dt.date) -> list[dict]:
    "The Through Tasks cards for both doors together, each on the trailing 28 days. The script refills them for one door."
    saves, editors = latest(counts, "tasks_saves_28d"), latest(counts, "tasks_editors_28d")
    all_editors = latest(counts, "book_editors_28d")
    days = day_keys(today)
    not_found = [sum_gathered(docs, f"{door}_not_found_1d", days) for door in ("tasks_page", "book_page")]
    not_found_total = None if all(n is None for n in not_found) else sum(n or 0 for n in not_found)
    answers = None if not_found_total is None or saves is None else not_found_total + saves
    return [
        card(
            "saves",
            _("Tasks saves"),
            _("Edits saved through Tasks: on a Tasks page, or in the drawer on a book's page."),
            format_count(saves),
            detail=_("%(share)s of all edits", share=share(saves, edits)) if share(saves, edits) else "",
        ),
        card(
            "tasks_editors",
            _("Tasks editors"),
            _("People who saved an edit through Tasks. In week and month views, someone who saved on several days counts once."),
            format_count(editors),
            detail=_("%(share)s of all editors", share=share(editors, all_editors)) if share(editors, all_editors) else "",
        ),
        card(
            "saves_per_editor",
            _("Saves per Tasks editor"),
            _("Tasks saves for each person who saved one."),
            f"{saves / editors:.1f}" if saves is not None and editors else "—",
            detail=_("vs ≈ %(count)s edits per editor overall", count=commify(round(edits / all_editors))) if edits and all_editors else "",
        ),
        card(
            "not_found",
            _("Couldn't find it"),
            _("Answers that a detail couldn't be found, or Not sure, instead of a save. Once enough people give one, the detail stops being asked for."),
            format_count(not_found_total),
            detail=_("%(share)s of answers", share=share(not_found_total, answers)) if share(not_found_total, answers) else "",
        ),
    ]


# Below this many saves (or fills) in the window, a share is mostly noise, so the page leaves it out.
GUARDRAIL_MIN_SAMPLE = 20


def build_undone_rate(undone: int | None, total: int | None) -> dict:
    "An undone count over the trailing 28 days, its total and the share: None without `GUARDRAIL_MIN_SAMPLE` behind it."
    share = f"{undone / total:.1%}" if undone is not None and total is not None and total >= GUARDRAIL_MIN_SAMPLE else None
    return {"undone": format_count(undone), "total": format_count(total), "share": share}


def build_guardrail(counts: dict) -> dict:
    """Tasks saves undone, by door, beside the same check on the same fields filled outside Tasks, so the rate has something
    to be compared with."""
    undone, total = latest(counts, "tasks_saves_undone_28d"), latest(counts, "tasks_saves_28d")
    book_undone, book_total = latest(counts, "book_page_saves_undone_28d"), latest(counts, "book_page_saves_28d")
    return {
        "tasks": {
            "all": build_undone_rate(undone, total),
            "tasks_page": build_undone_rate(less(undone, book_undone), less(total, book_total)),
            "book_page": build_undone_rate(book_undone, book_total),
        },
        "other": build_undone_rate(latest(counts, "other_fills_undone_28d"), latest(counts, "other_fills_28d")),
        "min_sample": GUARDRAIL_MIN_SAMPLE,
    }


def format_people(people: int | None) -> str:
    "How many people have saved for an initiative, as a figure line: a bold count and its noun."
    if people is None:
        return _("<b>—</b> people have helped")
    return ungettext("<b>%(count)s</b> person has helped", "<b>%(count)s</b> people have helped", people, count=commify(people))


def build_initiatives(docs: list[dict]) -> list[dict]:
    """Every initiative in the registry with its latest snapshot. A figure is a dash until the
    stats script has counted that initiative, which it does from the first run after its list is frozen."""
    by_day = [initiative_counts(doc) for doc in reversed(docs)]
    headline = initiatives.headline().slug
    result = []
    for initiative in initiatives.listed():
        snap = next((day[initiative.slug] for day in by_day if initiative.slug in day), {})
        open_gaps, editions = snap.get("open"), snap.get("editions")
        slots = (editions or 0) * len(initiative.fields)
        # Rounded down, like initiatives.progress, so it only reads 100% when nothing is left.
        # Snapshots since work details were counted once per work carry the percent; older ones are worked out here.
        percent = snap["percent"] if "percent" in snap else (slots - open_gaps) * 100 // slots if open_gaps is not None and slots else None
        finished = initiative.status() == "ended"
        result.append(
            initiatives.describe(initiative)
            | {
                "slug": initiative.slug,
                # The headline project is what /tasks opens on, so its link carries no parameter, as on the Tasks page.
                "url": "/tasks" if initiative.slug == headline else f"/tasks?{urlencode({'initiative': initiative.slug})}",
                # The details open when it started, which the percent counts against: the top of its chart.
                "start": (initiative.start or {}).get("open") or (slots if "percent" not in snap else None) or None,
                "finished": finished,
                "complete": finished or (percent is not None and percent >= initiative.goal),
                "goal": _("Goal: %(percent)s%%", percent=initiative.goal),
                "open": format_count(open_gaps),
                "done": format_count(snap.get("done")),
                "not_found": format_count(snap.get("not_found")),
                "editions": format_count(editions),
                "people": format_people(snap.get("people")),
                "percent": "—" if percent is None else f"{percent}%",
            }
        )
    return result


def field_totals(docs: list[dict], key: str) -> dict[str, int]:
    totals: dict[str, int] = {}
    for doc in docs:
        for field, count in (doc.get(key) or {}).items():
            totals[field] = totals.get(field, 0) + count
    return totals


def build_saves_by_field(docs: list[dict], door: str = "all") -> list[dict]:
    "Tasks saves over `docs` by the field they filled, from `door` or both, most first, each with its share of the total."
    totals = field_totals(docs, "book_page_saves_by_field_1d" if door == "book_page" else "tasks_saves_by_field_1d")
    if door == "tasks_page":
        book_page = field_totals(docs, "book_page_saves_by_field_1d")
        totals = {field: n for field, count in totals.items() if (n := count - book_page.get(field, 0)) > 0}
    total, peak = sum(totals.values()), max(totals.values(), default=0)
    guides = get_field_guides()
    return [
        {
            "label": guides[field].label if field in guides else field,
            "count": commify(count),
            "share": f"{count / total:.0%}",
            "width": round(count / peak * 100),
        }
        for field, count in sorted(totals.items(), key=lambda item: -item[1])
    ]


SCOPES = ("all", "tasks")
DOORS = ("all", "tasks_page", "book_page")
# The Events report, where opening a task or the book page's drawer is counted (TaskForm, BookFill). The page counts only saves.
MATOMO_EVENTS_URL = "https://matomo.archive.org/index.php?module=CoreHome&action=index&idSite=6&period=day&date=yesterday#?idSite=6&period=day&date=yesterday&category=General_Actions&subcategory=Events_Events"


def build_tasks_stats_page(scope: str = "all", door: str = "all") -> dict:
    keys = [
        "book_editors_28d",
        "new_book_editors_28d",
        "tasks_saves_28d",
        "tasks_editors_28d",
        "tasks_saves_undone_28d",
        "book_page_saves_28d",
        "book_page_saves_undone_28d",
        "other_fills_28d",
        "other_fills_undone_28d",
    ]
    docs = get_count_docs(28)
    counts = rolling_counts(docs, keys)
    today = dt.date.today()
    edits = window_sum(docs, "book_edits", day_keys(today))
    since = (today - dt.timedelta(days=27)).strftime("counts-%Y-%m-%d")
    window = [d for d in docs if d["_key"] >= since]
    return {
        "scope": scope if scope in SCOPES else "all",
        "door": door if door in DOORS else "all",
        "doors": build_doors(),
        "cards": {
            "all": build_editing_cards(counts, docs, today),
            "tasks": build_tasks_stats_cards(counts, docs, edits, today),
        },
        "guardrail": build_guardrail(counts),
        "initiatives": build_initiatives(docs),
        "saves_by_field": {d: build_saves_by_field(window, d) for d in DOORS},
        "matomo_events_url": MATOMO_EVENTS_URL,
    }


class tasks_stats(app.view):
    path = "/stats/tasks"

    def GET(self):
        i = web.input(scope="all", door="all", _method="GET")
        return app.render_template("stats/tasks", page=build_tasks_stats_page(i.scope, i.door))
