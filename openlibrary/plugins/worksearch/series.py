"""How a book's series are shown: the chip above its title ("#3 of 7 in Harry Potter"), and the book page's Series section."""

from __future__ import annotations

import contextlib
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx2
from markupsafe import Markup

from openlibrary.core.helpers import urlsafe
from openlibrary.plugins.upstream.mybooks import shelf_button_for
from openlibrary.plugins.upstream.utils import get_coverstore_public_url
from openlibrary.plugins.worksearch.search import get_solr
from openlibrary.utils.async_utils import async_bridge

if TYPE_CHECKING:
    from openlibrary.core.models import Work

logger = logging.getLogger("openlibrary.worksearch")

# Matches Series.SEED_LIMIT: the series page lists no more than this either.
MAX_BOOKS_PER_SERIES = 100
MAX_BOOKS_PER_QUERY = 1000
# Positions are free text: a number past this is a typo or worse, and is left out of totals.
MAX_SERIES_POSITION = 1000


def series_olid(key: str) -> str:
    return key.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class SeriesEdge:
    """A book's place in one series.

    :param key: the series' OLID, without the /series/ prefix.
    :param name: the series' name, or its OLID when the record has none.
    :param position: as a librarian typed it: "3", "2.5", "1-7" or free text.
    :param total: `series_total()` of the series' positions, when they were looked up.
    :param show_name: false on the series' own page, where the chip needn't repeat the name on every row.
    """

    key: str
    name: str
    position: str | None
    total: int | None = None
    show_name: bool = True

    @property
    def url(self) -> str:
        return f"/series/{self.key}/{urlsafe(self.name)}"

    @property
    def number(self) -> str | None:
        """The position when it is a number or a range of them, so it reads after a "#"."""
        position = (self.position or "").strip()
        return position if re.fullmatch(r"\d+(\.\d+)?(\s*-\s*\d+)?", position) else None

    @property
    def shown_total(self) -> int | None:
        """The total to print: beside a whole-numbered position it doesn't contradict, and never "1 of 1".

        A series with one book on file is far more often one the catalog has barely started than a series of one.
        """
        if self.total and self.total > 1 and (number := self.number) and number.isdigit() and int(number) <= self.total:
            return self.total
        return None


def series_total(positions: Iterable[str]) -> int | None:
    """How many main books a series has, when the catalog has an unbroken run of them from 1.

    With books 1, 2 and 5 on file there is no knowing where the series ends, so there is no total.
    A collection stands in for the books it holds: "1-9" covers nine.
    """
    covered: set[int] = set()
    for position in positions:
        if match := re.fullmatch(r"(?:(\d+)\s*-\s*)?(\d+)", position.strip()):
            first, last = int(match.group(1) or match.group(2)), int(match.group(2))
            if last <= MAX_SERIES_POSITION:
                covered.update(range(first, last + 1))
    highest = max(covered, default=0)
    return highest if highest and covered >= set(range(1, highest + 1)) else None


@dataclass(frozen=True)
class SeriesBook:
    key: str
    title: str
    position: str
    cover_id: int | None
    authors: tuple[str, ...]
    subtitle: str | None = None

    @property
    def url(self) -> str:
        return f"{self.key}/{urlsafe(self.title or '-')}"

    @property
    def cover_url(self) -> str | None:
        return f"{get_coverstore_public_url()}/b/id/{self.cover_id}-M.jpg" if self.cover_id else None

    def shelf_button(self) -> Markup:
        """The cover's save button; book-state.js fills in the reader's shelf."""
        return Markup(shelf_button_for({"key": self.key, "title": self.title}, variant="icon", async_load=True, slot="overlay"))

    def short_title(self, series_name: str) -> str:
        """The part of the title that tells this book apart from the rest of its series.

        "Captain Underpants and the Attack of the Talking Toilets" -> "The Attack of the Talking Toilets";
        a title that is only the series' name gives way to its subtitle.
        """
        title, name = self.title.strip(), series_name.strip()
        if title.lower() == name.lower():
            return self.subtitle or title
        if name and re.match(rf"{re.escape(name)}(?!\w)", title, flags=re.IGNORECASE):
            rest = re.sub(r"^(and|&)\s+", "", title[len(name) :].lstrip(" :,-\u2013\u2014"), flags=re.IGNORECASE)
            # "(series) 1-4" and "1-12" don't stand alone as titles.
            if len(rest) > 3 and rest[0].isalpha():
                return rest[0].upper() + rest[1:]
        return title


@dataclass(frozen=True)
class WorkSeries:
    """One of a work's series, for the book page: the work's place in it, and its books in reading order."""

    edge: SeriesEdge
    books: list[SeriesBook]
    work_key: str
    # False when Solr has more books than `books` holds, so its length is not the series' size.
    complete: bool = True

    @property
    def current_index(self) -> int:
        """Where the work is in `books`; 0 when Solr doesn't have it in the series yet."""
        return next((index for index, book in enumerate(self.books) if book.key == self.work_key), 0)

    @property
    def has_other_books(self) -> bool:
        """Whether there is a series to show: a row holding only the book being looked at says nothing."""
        return any(book.key != self.work_key for book in self.books)


async def _series_members_async(olids: Iterable[str], fields: list[str]) -> tuple[list[tuple[str, str, Any]], bool]:
    """(series OLID, position, Solr doc) for the books of these series, from one Solr query, and whether that is all of them.

    The books left out of a partial answer could be in any of the series, and the rest can still run
    unbroken from 1, so no total can be counted from it.
    A failed query yields nothing: a page then shows its series without their books or totals rather than not at all.
    """
    olids = sorted({olid for olid in olids if re.fullmatch(r"OL\d+L", olid)})
    if not olids:
        return [], True
    try:
        result = await get_solr().select_async(
            f"series_key:({' OR '.join(olids)})",
            fields=[*fields, "series_key", "series_position"],
            rows=min(len(olids) * MAX_BOOKS_PER_SERIES, MAX_BOOKS_PER_QUERY),
            request_label="SERIES_BOOKS",
        )
    except httpx2.HTTPError, KeyError, ValueError:
        logger.warning("Series books lookup failed for %s", olids, exc_info=True)
        return [], True
    wanted = set(olids)
    members = []
    for doc in result["docs"]:
        positions = doc.get("series_position") or []
        for index, olid in enumerate(doc.get("series_key") or []):
            if olid in wanted:
                members.append((olid, positions[index] if index < len(positions) else "", doc))
    return members, result.num_found <= len(result.docs)


async def get_series_positions_async(olids: Iterable[str]) -> dict[str, list[str]]:
    """The positions of each series' books.

    A series Solr has no books for is left out, and so is every series when the query fails or
    matches more books than it returns: the chips then show a book's place without the series' total.
    """
    members, complete = await _series_members_async(olids, ["key"])
    if not complete:
        return {}
    positions: dict[str, list[str]] = {}
    for olid, position, _doc in members:
        positions.setdefault(olid, []).append(position)
    return positions


def _sort_key(book: SeriesBook) -> tuple[int, float, float, str]:
    """Reading order: numbered books, then unnumbered ones, then collections ("1-7"), narrowest first.

    The same order as the series page, which sorts with `get_work_sort_key` in openlibrary/core/lists/model.py;
    that module imports this one's package, so it can't be imported here.
    """
    position = book.position.strip()
    with contextlib.suppress(ValueError):
        return (0, 0, float(position), book.key)
    if match := re.fullmatch(r"(\d+)\s*-\s*(\d+)", position):
        lower, upper = int(match.group(1)), int(match.group(2))
        return (2, upper - lower, lower, book.key)
    return (1, 0, 0, book.key)


async def get_series_books_async(olids: Iterable[str]) -> tuple[dict[str, list[SeriesBook]], bool]:
    """The books of each series, in reading order, and whether that is all of them; a series Solr has no books for is left out."""
    members, complete = await _series_members_async(olids, ["key", "title", "subtitle", "cover_i", "author_name"])
    books: dict[str, list[SeriesBook]] = {}
    for olid, position, doc in members:
        books.setdefault(olid, []).append(
            SeriesBook(
                key=doc["key"],
                title=doc.get("title") or "",
                position=position,
                cover_id=doc.get("cover_i"),
                authors=tuple(doc.get("author_name") or []),
                subtitle=doc.get("subtitle"),
            )
        )
    return {olid: sorted(series_books, key=_sort_key) for olid, series_books in books.items()}, complete


get_series_books = async_bridge.wrap(get_series_books_async)


def solr_doc_series(doc: Any) -> list[tuple[str, str | None, str | None]]:
    """A Solr work's series as (key, name, position), first one first, from a search page's doc or a raw Solr one."""
    if doc.get("series"):
        return [(edge["series"]["key"], edge["series"].get("name"), edge.get("position")) for edge in doc["series"]]
    names = doc.get("series_name") or []
    positions = doc.get("series_position") or []
    return [
        (key, names[index] if index < len(names) else None, positions[index] if index < len(positions) else None)
        for index, key in enumerate(doc.get("series_key") or [])
    ]


async def get_series_totals_async(docs: Iterable[Any]) -> dict[str, int]:
    """Each series' total, keyed by OLID, for every series that one page of Solr works shows."""
    olids = {series_olid(series[0]) for doc in docs for series in solr_doc_series(doc)}
    positions = await get_series_positions_async(olids)
    return {olid: total for olid, series_positions in positions.items() if (total := series_total(series_positions))}


get_series_totals = async_bridge.wrap(get_series_totals_async)


def get_work_series(work: Work | None) -> list[WorkSeries]:
    """Every series a work is in, first one first, each with its books and total."""
    edges = [edge for edge in (work and work.get("series")) or [] if edge.get("series") and edge["series"].get("key")]
    if not work or not edges:
        return []
    books, complete = get_series_books(series_olid(edge["series"]["key"]) for edge in edges)
    series = []
    for edge in edges:
        olid = series_olid(edge["series"]["key"])
        series_books = books.get(olid, [])
        total = series_total(book.position for book in series_books) if complete else None
        series.append(WorkSeries(SeriesEdge(olid, edge["series"].get("name") or olid, edge.get("position"), total), series_books, work.key, complete))
    return series
