import json
import logging
from collections import defaultdict

import web

from infogami.utils import delegate
from infogami.utils.view import require_login
from openlibrary import accounts
from openlibrary.core.bookshelves import Bookshelves
from openlibrary.core.bookshelves_events import BookshelfEvent, BookshelvesEvents
from openlibrary.core.models import Edition
from openlibrary.core.ratings import Ratings
from openlibrary.i18n import gettext as _
from openlibrary.plugins.upstream.checkins import is_valid_date, make_date_string
from openlibrary.utils import extract_numeric_id_from_olid
from openlibrary.utils.async_utils import async_bridge

logger = logging.getLogger("openlibrary.dataimporter")

_DEFAULT_SHELVES = {
    "to_read": 1,
    "currently_reading": 2,
    "read": 3,
    "did_not_finish": Bookshelves.PRESET_BOOKSHELVES["Stopped Reading"],
}


def _normalize_shelf_name(name: str) -> str:
    """Standardizes shelf names for consistent lookup and creation."""
    return name.strip().lower().translate(str.maketrans(" -", "__"))


def _get_edition_from_isbn(isbn, isbn_cache):
    """Retrieves an Edition via ISBN/ASIN, using a memory cache to avoid redundant lookups."""
    if not isbn:
        return None

    isbn_val, asin = Edition.get_isbn_or_asin(isbn)
    if not Edition.is_valid_identifier(isbn_val, asin):
        return None

    forms = Edition.get_identifier_forms(isbn_val, asin)

    for f in forms:
        if f in isbn_cache:
            return isbn_cache[f]

    edition = Edition.from_isbn(isbn)
    if edition:
        for f in forms:
            isbn_cache[f] = edition

    return edition


def _prepare_context(user):
    """Initializes the memory state shared by all the books of one request."""
    return {
        "lists_map": {  # list-name: list object
            _normalize_shelf_name(lst.name): lst for lst in user.get_lists(limit=None) if getattr(lst, "name", None)
        },
        "isbn_cache": {},
        "works_in_list_cache": {},
        "lists_to_save": set(),  # Tracks dirty lists
        "pending_seeds": defaultdict(list),  # Queues new books to be added to custom lists
    }


def _process_this_books_shelves(book, user, username, work_id, work_key, edition_id, ctx):
    """Maps Goodreads shelves to Open Library shelves/lists, and handles list/book insertions."""
    shelves = {_normalize_shelf_name(s) for s in book.get("shelves", [])}

    # A work has one default shelf, and the export can list a did-not-finish book as "read" too.
    if "did_not_finish" in shelves:
        shelves -= _DEFAULT_SHELVES.keys() - {"did_not_finish"}

    for norm_shelf in shelves:
        # 1. Handle creation of completely new custom lists
        if norm_shelf not in _DEFAULT_SHELVES and norm_shelf not in ctx["lists_map"]:
            new_list = user.new_list(
                norm_shelf.replace("_", " ").title(),
                "Imported from Goodreads",
                seeds=[],
            )
            ctx["lists_map"][norm_shelf] = new_list
            ctx["lists_to_save"].add(norm_shelf)

        # 2. Handle default Open Library shelves (Want to Read, Currently Reading, Already Read, Stopped Reading)
        if norm_shelf in _DEFAULT_SHELVES:
            async_bridge.run(Bookshelves.add(username, _DEFAULT_SHELVES[norm_shelf], work_id, edition_id=edition_id))

        # 3. Handle adding books to custom lists
        elif norm_shelf in ctx["lists_map"]:
            target_list = ctx["lists_map"][norm_shelf]

            # Lazy-load existing seeds for this list into memory on first access
            if norm_shelf not in ctx["works_in_list_cache"]:
                ctx["works_in_list_cache"][norm_shelf] = {s.key if hasattr(s, "key") else s.get("key") for s in (getattr(target_list, "seeds", []) or [])}

            if work_key in ctx["works_in_list_cache"][norm_shelf]:
                continue

            ctx["pending_seeds"][norm_shelf].append({"key": work_key})
            ctx["lists_to_save"].add(norm_shelf)
            ctx["works_in_list_cache"][norm_shelf].add(work_key)


def _process_this_books_rating(book, username, work_id, edition_id) -> str | None:
    """Saves the 1-5 star rating. Returns the reason if it could not be saved."""
    raw_rating = book.get("rating")

    if not raw_rating or raw_rating == "0":
        return None

    try:
        rating_val = int(raw_rating)
        if not 1 <= rating_val <= 5:
            raise ValueError("Rating out of range")
        async_bridge.run(Ratings.add(username=username, work_id=work_id, rating=rating_val, edition_id=edition_id))
    except Exception:
        logger.exception(f"Failed to add rating '{raw_rating}' for row {book.get('row_id', '')}")
        return _("Failed to add rating")
    return None


def _parse_date_read(raw_date_read) -> tuple[int, int | None, int | None]:
    """
    Returns the year, month and day of a "Date Read" value.

    >>> _parse_date_read("2025/03/09")
    (2025, 3, 9)
    >>> _parse_date_read("09-03-2025")
    (2025, 3, 9)
    >>> _parse_date_read("03/2025")
    (2025, 3, None)
    >>> _parse_date_read("2025")
    (2025, None, None)
    """
    parts = [int(p) for p in str(raw_date_read).replace("/", "-").split("-") if p.strip()]
    if not 1 <= len(parts) <= 3:
        raise ValueError(f"Unknown date format: {raw_date_read}")
    # Goodreads exports YYYY/MM/DD. Without a leading year, assume dd-mm-yyyy or mm-yyyy.
    if parts[0] <= 31:
        parts.reverse()
    year = parts[0]
    month = parts[1] if len(parts) > 1 else None
    day = parts[2] if len(parts) > 2 else None
    if not is_valid_date(year, month, day):
        raise ValueError(f"Invalid date: {raw_date_read}")
    return year, month, day


def _process_this_book_date_read(book, username, work_id, edition_id) -> str | None:
    """Saves the completion date. Returns the reason if it could not be saved."""
    raw_date_read = book.get("date_read")

    if not raw_date_read:
        return None

    try:
        year, month, day = _parse_date_read(raw_date_read)
        async_bridge.run(
            BookshelvesEvents.create_event(
                username,
                int(work_id),
                int(edition_id),
                make_date_string(year, month, day),
                event_type=BookshelfEvent.FINISH,
            )
        )
    except Exception:
        logger.exception(f"Failed to save date_read '{raw_date_read}' for row {book.get('row_id', '')}")
        return _("Failed to set the read date")
    return None


def _process_book(book, user, username, ctx):
    """Master processor for resolving a book's identity and delegating its data processing."""
    if not isinstance(book, dict):
        return {
            "row_id": None,
            "status": "error",
            "reason": _("Invalid book format payload. Expected a dictionary object."),
        }

    row_id = book.get("row_id", "")

    isbn = str(book.get("isbn", "")).replace('="', "").replace('"', "").strip()
    isbn13 = str(book.get("isbn13", "")).replace('="', "").replace('"', "").strip()

    if not isbn and not isbn13:
        return {"row_id": row_id, "status": "error", "reason": _("No valid ISBN provided")}

    try:
        edition = _get_edition_from_isbn(isbn13, ctx["isbn_cache"]) or _get_edition_from_isbn(isbn, ctx["isbn_cache"])
        if not edition or not getattr(edition, "works", None):
            return {
                "row_id": row_id,
                "status": "error",
                "reason": _("Book not found in Open Library"),
            }

        work_key = edition.works[0]["key"] if isinstance(edition.works[0], dict) else getattr(edition.works[0], "key", None)
        if not work_key:
            return {
                "row_id": row_id,
                "status": "error",
                "reason": _("Missing Work mapping"),
            }

        work_id = extract_numeric_id_from_olid(work_key)
        edition_id = extract_numeric_id_from_olid(edition.key)

        # Shelves come first: Ratings.add() shelves a book that has no shelf yet as "Already Read".
        _process_this_books_shelves(book, user, username, work_id, work_key, edition_id, ctx)
        warnings = [
            _process_this_books_rating(book, username, work_id, edition_id),
            _process_this_book_date_read(book, username, work_id, edition_id),
        ]

        return {"row_id": row_id, "status": "success", "warnings": [w for w in warnings if w]}

    except Exception as e:
        logger.error(f"Error processing book with Row ID {row_id}: {e}", exc_info=True)
        return {"row_id": row_id, "status": "error", "reason": _("Internal server error")}


def _save_lists(ctx):
    """Saves the custom lists that were created or got new books."""
    for list_name in ctx["lists_to_save"]:
        target_list = ctx["lists_map"][list_name]

        if list_name in ctx["pending_seeds"]:
            target_list.seeds = list(getattr(target_list, "seeds", []) or []) + ctx["pending_seeds"][list_name]

        target_list._save(comment="Added books via Goodreads import")


class process_imports(delegate.page):
    path = "/account/import/process/goodreads"

    @require_login
    def POST(self):
        raw = web.data()

        if not raw:
            return delegate.RawText(
                json.dumps({"error": "missing_body"}),
                status="400 Bad Request",
                content_type="application/json",
            )

        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return delegate.RawText(
                json.dumps({"error": "invalid_json"}),
                status="400 Bad Request",
                content_type="application/json",
            )

        books = data.get("books")
        if not isinstance(books, list):
            return delegate.RawText(
                json.dumps({"error": "books_must_be_list"}),
                status="400 Bad Request",
                content_type="application/json",
            )

        try:
            user = accounts.get_current_user()
            username = user.get_username()

            ctx = _prepare_context(user)

            results = [_process_book(book, user, username, ctx) for book in books]

            _save_lists(ctx)

            return delegate.RawText(json.dumps({"results": results}), content_type="application/json")

        except Exception as e:
            logger.error(f"Error in process_imports: {e}", exc_info=True)
            raise web.HTTPError(
                "500 Internal Server Error",
                headers={"Content-Type": "application/json"},
            )


def setup():
    pass
