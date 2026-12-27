from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
import web

from openlibrary.core.bookshelves_events import BookshelfEvent
from openlibrary.plugins.upstream import data_import

EDITION = web.storage(key="/books/OL1M", works=[{"key": "/works/OL2W"}])


@pytest.fixture
def writes():
    """Records the shelf, rating and check-in writes, in order."""
    recorder = MagicMock()
    recorder.shelf = AsyncMock()
    recorder.rating = AsyncMock()
    recorder.event = AsyncMock()
    with (
        patch.object(data_import.Edition, "from_isbn", return_value=EDITION),
        patch.object(data_import.Bookshelves, "add", recorder.shelf),
        patch.object(data_import.Ratings, "add", recorder.rating),
        patch.object(data_import.BookshelvesEvents, "create_event", recorder.event),
        patch.object(data_import, "_", lambda s: s),
    ):
        yield recorder


@pytest.fixture
def user():
    user = MagicMock()
    user.get_lists.return_value = []
    return user


def process(user, **book):
    ctx = data_import._prepare_context(user)
    result = data_import._process_book({"row_id": "1", "isbn": "0142402494", **book}, user, "alice", ctx)
    return result, ctx


def test_writes_shelf_before_rating_and_date(writes, user):
    result, _ctx = process(user, shelves=["to-read"], rating="4", date_read="2025/03/09")
    assert result == {"row_id": "1", "status": "success", "warnings": []}
    assert writes.mock_calls == [
        call.shelf("alice", 1, "2", edition_id="1"),
        call.rating(username="alice", work_id="2", rating=4, edition_id="1"),
        call.event("alice", 2, 1, "2025-03-09", event_type=BookshelfEvent.FINISH),
    ]


def test_rating_and_date_failures_are_warnings(writes, user):
    writes.rating.side_effect = RuntimeError
    result, _ctx = process(user, shelves=["read"], rating="4", date_read="2025/13/45")
    assert result["status"] == "success"
    assert result["warnings"] == ["Failed to add rating", "Failed to set the read date"]
    writes.event.assert_not_called()


def test_shelf_failure_is_an_error(writes, user):
    writes.shelf.side_effect = RuntimeError
    result, _ctx = process(user, shelves=["read"], rating="4")
    assert result["status"] == "error"
    writes.rating.assert_not_called()


def test_custom_shelf_becomes_a_list_without_duplicates(writes, user):
    new_list = MagicMock(seeds=[])
    user.new_list.return_value = new_list
    ctx = data_import._prepare_context(user)
    for row_id in ("1", "2"):
        data_import._process_book({"row_id": row_id, "isbn": "0142402494", "shelves": ["my-shelf"]}, user, "alice", ctx)
    data_import._save_lists(ctx)
    user.new_list.assert_called_once_with("My Shelf", "Imported from Goodreads", seeds=[])
    assert new_list.seeds == [{"key": "/works/OL2W"}]
    new_list._save.assert_called_once()
    writes.shelf.assert_not_called()


@pytest.mark.parametrize("shelves", [["did-not-finish"], ["did-not-finish", "read"], ["read", "did-not-finish"], ["to-read", "Did Not Finish"]])
def test_did_not_finish_goes_to_stopped_reading(writes, user, shelves):
    result, ctx = process(user, shelves=shelves)
    assert result["status"] == "success"
    writes.shelf.assert_called_once_with("alice", 4, "2", edition_id="1")
    assert not ctx["lists_to_save"]


def test_did_not_finish_keeps_custom_shelves(writes, user):
    _result, ctx = process(user, shelves=["did-not-finish", "read", "my-shelf"])
    writes.shelf.assert_called_once_with("alice", 4, "2", edition_id="1")
    assert ctx["lists_to_save"] == {"my_shelf"}


def test_rated_did_not_finish_stays_on_stopped_reading(user):
    """Runs the real Ratings.add(), which shelves some books as "Already Read"."""
    shelf_of_work = {}

    async def add(username, bookshelf_id, work_id, edition_id=None):
        shelf_of_work[int(work_id)] = bookshelf_id

    async def get_status(username, work_id):
        return shelf_of_work.get(int(work_id))

    with (
        patch.object(data_import.Edition, "from_isbn", return_value=EDITION),
        patch.object(data_import.Bookshelves, "add", side_effect=add),
        patch.object(data_import.Bookshelves, "get_users_read_status_of_work", side_effect=get_status),
        patch.object(data_import.Bookshelves, "reading_log_changed"),
        patch("openlibrary.core.ratings.execute", new_callable=AsyncMock) as execute,
    ):
        result, _ctx = process(user, shelves=["did-not-finish", "read"], rating="2")

    assert result == {"row_id": "1", "status": "success", "warnings": []}
    execute.assert_awaited_once()
    assert shelf_of_work == {2: 4}
