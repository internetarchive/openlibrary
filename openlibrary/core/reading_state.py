"""
A reader's shelf, rating and last finish date for a batch of works, in one
query per table: the opening state for `<ol-shelf-button>`.
"""

from __future__ import annotations

from typing import TypedDict

from openlibrary.core.bookshelves import Bookshelves
from openlibrary.core.bookshelves_events import BookshelfEvent, BookshelvesEvents
from openlibrary.core.ratings import Ratings
from openlibrary.utils.async_utils import async_bridge


class ReadingState(TypedDict):
    shelf: int | None
    rating: int | None
    read_date: str | None
    event_id: int | None
    owned: bool


async def get_reading_state(username: str, work_ids: list[int]) -> dict[int, ReadingState]:
    """Every requested work is present, with `None` where the reader has no state."""
    if not work_ids:
        return {}
    shelves = {row["work_id"]: row["bookshelf_id"] for row in await Bookshelves.get_users_read_status_of_works(username, work_ids)}
    ratings = await Ratings.get_users_ratings_of_works(username, work_ids)
    finishes = await BookshelvesEvents.get_latest_event_dates(username, work_ids, BookshelfEvent.FINISH)
    # Ownership is orthogonal to the shelf above (#7293): a book can be owned and
    # on any read-status shelf, so it is fetched separately.
    owned = await Bookshelves.get_owned_status_of_works(username, work_ids)
    return {
        work_id: {
            "shelf": shelves.get(work_id),
            "rating": ratings.get(work_id),
            "read_date": finishes[work_id]["event_date"] if work_id in finishes else None,
            "event_id": finishes[work_id]["id"] if work_id in finishes else None,
            "owned": work_id in owned,
        }
        for work_id in work_ids
    }


def get_reading_state_sync(username: str, work_ids: list[int]) -> dict[int, ReadingState]:
    return async_bridge.run(get_reading_state(username, work_ids))
