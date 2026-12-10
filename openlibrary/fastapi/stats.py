"""The daily series behind /stats/tasks, for charts that can pick their own range and granularity."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel

from openlibrary.core import admin, cache
from openlibrary.utils.dateutil import MINUTE_SECS
from openlibrary.utils.request_context import site

router = APIRouter()

# Enough for a 12-month view with a previous period to compare the first weeks against.
MAX_DAYS = 400
# The keys the page may ask for. `_1d` keys are per day; 7d and 28d are rolling windows ending that day; the
# initiatives' snapshots come separately. All written by scripts/store_counts.py from openlibrary/admin/numbers.py.
SERIES_KEYS = (
    "book_edits",
    "book_editors_1d",
    "book_editors_7d",
    "book_editors_28d",
    "new_book_editors_1d",
    "new_book_editors_7d",
    "new_book_editors_28d",
    "tasks_saves_1d",
    "tasks_saves_28d",
    "tasks_saves_undone_28d",
    "other_fills_28d",
    "other_fills_undone_28d",
    "tasks_editors_1d",
    "tasks_editors_7d",
    "tasks_editors_28d",
    # The same by door: the book page's drawer, and Tasks pages. A Tasks page's saves are the `tasks_` count less the book page's.
    "book_page_saves_1d",
    "book_page_saves_28d",
    "book_page_saves_undone_28d",
    "book_page_editors_1d",
    "book_page_editors_7d",
    "book_page_editors_28d",
    "tasks_page_editors_1d",
    "tasks_page_editors_7d",
    "tasks_page_editors_28d",
    "book_page_not_found_1d",
    "tasks_page_not_found_1d",
)


class TasksSeries(BaseModel):
    dates: list[str]
    """One ISO date per calendar day, oldest first, ending today, which is still being gathered. Every list below lines up with it."""
    series: dict[str, list[int | None]]
    """Each key in `SERIES_KEYS`; None on a day without a count."""
    saves_by_field: list[dict[str, int] | None]
    """The day's Tasks saves by field filled."""
    initiatives: dict[str, list[int | None]]
    """Details still open on each initiative's list, by slug; None on a day without its snapshot."""


# Plain def: the store reads are blocking I/O, so the route runs in the threadpool.
@cache.memoize(engine="memcache", key="stats.tasks_count_docs", expires=15 * MINUTE_SECS)
def _count_docs_by_day() -> dict[str, dict]:
    """The last `MAX_DAYS` count docs, by date. Gathered hourly, so a quarter hour of staleness is within noise."""
    return {doc["_key"].removeprefix("counts-"): doc for doc in admin.read_count_docs(site.get(), MAX_DAYS)}


def initiative_series(day_docs: list[dict]) -> dict[str, list[int | None]]:
    """Each initiative's open details across ``day_docs``, for every initiative any of them has a snapshot of."""
    by_day = [admin.initiative_counts(doc) for doc in day_docs]
    slugs = dict.fromkeys(slug for counts in by_day for slug in counts)
    return {slug: [counts.get(slug, {}).get("open") for counts in by_day] for slug in slugs}


@router.get("/stats/tasks.json", response_model=TasksSeries)
def tasks_series(
    days: Annotated[int, Query(gt=0, le=MAX_DAYS, description="How many days up to today.")] = 90,
) -> TasksSeries:
    """The counts behind /stats/tasks as aligned daily series, one entry per calendar day whether or not it was gathered."""
    docs = _count_docs_by_day()
    today = datetime.now(UTC).date()
    dates = [(today - timedelta(days=i)).isoformat() for i in reversed(range(days))]
    day_docs = [docs.get(d, {}) for d in dates]
    return TasksSeries(
        dates=dates,
        series={key: [doc.get(key) for doc in day_docs] for key in SERIES_KEYS},
        saves_by_field=[doc.get("tasks_saves_by_field_1d") for doc in day_docs],
        initiatives=initiative_series(day_docs),
    )
