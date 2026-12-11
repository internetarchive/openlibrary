"""How a book's series are shown: the chip above its title, and the book page's Series section."""

from __future__ import annotations

import contextlib
import logging
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx

from openlibrary.core.helpers import urlsafe
from openlibrary.i18n import ungettext
from openlibrary.plugins.upstream.utils import commify_list, get_coverstore_public_url
from openlibrary.plugins.worksearch.search import get_solr
from openlibrary.utils.async_utils import async_bridge

if TYPE_CHECKING:
    from openlibrary.core.models import Work

logger = logging.getLogger("openlibrary.worksearch")

# Matches Series.SEED_LIMIT: the series page lists no more than this either.
MAX_BOOKS_PER_SERIES = 100
MAX_BOOKS_PER_QUERY = 1000
SUMMARY_AUTHORS = 2


def series_olid(key: str) -> str:
    return key.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class SeriesEdge:
    """A book's place in one series.

    :param key: the series' OLID, without the /series/ prefix.
    :param name: the series' name, or its OLID when the record has none.
    :param position: as a librarian typed it: "3", "2.5", "1-7" or free text.
    :param total: `series_total()` of the series' books, when they were looked up.
    """

    key: str
    name: str
    position: str | None
    total: int | None = None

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


@dataclass(frozen=True)
class SeriesBook:
    key: str
    title: str
    position: str
    cover_id: int | None
    authors: tuple[str, ...]
    first_publish_year: int | None

    @property
    def url(self) -> str:
        return f"{self.key}/{urlsafe(self.title or '-')}"

    @property
    def cover_url(self) -> str | None:
        return f"{get_coverstore_public_url()}/b/id/{self.cover_id}-M.jpg" if self.cover_id else None

    @property
    def is_numbered(self) -> bool:
        return self.position.strip().isdigit()


@dataclass(frozen=True)
class WorkSeries:
    """One of a work's series, for the book page: the work's place in it, and its books in reading order."""

    edge: SeriesEdge
    books: list[SeriesBook]
    work_key: str

    @property
    def summary(self) -> str:
        return series_summary(self.books)

    @property
    def current_index(self) -> int:
        """Where the work is in `books`; 0 when Solr doesn't have it in the series yet."""
        return next((index for index, book in enumerate(self.books) if book.key == self.work_key), 0)

    @property
    def has_other_books(self) -> bool:
        """Whether there is a series to show: a row holding only the book being looked at says nothing."""
        return any(book.key != self.work_key for book in self.books)


def series_total(books: Iterable[SeriesBook]) -> int | None:
    """How many main books a series has, when the catalog has an unbroken run of them from 1.

    With books 1, 2 and 5 on file there is no knowing where the series ends, so there is no total.
    A collection stands in for the books it holds: "1-9" covers nine.
    """
    covered: set[int] = set()
    for book in books:
        if match := re.fullmatch(r"(?:(\d+)\s*-\s*)?(\d+)", book.position.strip()):
            last = int(match.group(2))
            covered.update(range(int(match.group(1) or last), last + 1))
    highest = max(covered, default=0)
    return highest if highest and covered >= set(range(1, highest + 1)) else None


def _summary_authors(books: list[SeriesBook]) -> str | None:
    """The series' main authors: the most credited ones, leaving out anyone on fewer than half its books."""
    counts = Counter(author for book in books for author in dict.fromkeys(book.authors))
    names = [name for name, count in counts.most_common(SUMMARY_AUTHORS) if count * 2 >= len(books)]
    return commify_list(names) if names else None


def series_summary(books: list[SeriesBook]) -> str:
    """A sentence or two on a series: how many books, who wrote them and when it started."""
    if not books:
        return ""
    numbered = sum(1 for book in books if book.is_numbered)
    count = series_total(books) or len(books)
    authors = _summary_authors(books)
    year = min((book.first_publish_year for book in books if book.first_publish_year), default=None)

    if authors and year:
        summary = ungettext(
            "A series of %(count)s book by %(authors)s, first published in %(year)s.",
            "A series of %(count)s books by %(authors)s, first published in %(year)s.",
            count,
            count=count,
            authors=authors,
            year=year,
        )
    elif authors:
        summary = ungettext("A series of %(count)s book by %(authors)s.", "A series of %(count)s books by %(authors)s.", count, count=count, authors=authors)
    elif year:
        summary = ungettext(
            "A series of %(count)s book, first published in %(year)s.",
            "A series of %(count)s books, first published in %(year)s.",
            count,
            count=count,
            year=year,
        )
    else:
        summary = ungettext("A series of %(count)s book.", "A series of %(count)s books.", count, count=count)

    if numbered and (extras := len(books) - numbered):
        summary += " " + ungettext(
            "Plus %(count)s collection or companion book.",
            "Plus %(count)s collection or companion books.",
            extras,
            count=extras,
        )
    return summary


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


async def get_series_books_async(olids: Iterable[str]) -> dict[str, list[SeriesBook]]:
    """The books of each series, in reading order, from one Solr query.

    A series Solr has no books for is left out, and so is every series when the query fails:
    a page shows its series without their books rather than not at all.
    """
    olids = sorted({olid for olid in olids if re.fullmatch(r"OL\d+L", olid)})
    if not olids:
        return {}
    try:
        result = await get_solr().select_async(
            f"series_key:({' OR '.join(olids)})",
            fields=["key", "title", "cover_i", "author_name", "first_publish_year", "series_key", "series_position"],
            rows=min(len(olids) * MAX_BOOKS_PER_SERIES, MAX_BOOKS_PER_QUERY),
            request_label="SERIES_BOOKS",
        )
    except httpx.HTTPError, KeyError, ValueError:
        logger.warning("Series books lookup failed for %s", olids, exc_info=True)
        return {}
    wanted = set(olids)
    books: dict[str, list[SeriesBook]] = {}
    for doc in result["docs"]:
        positions = doc.get("series_position") or []
        for index, olid in enumerate(doc.get("series_key") or []):
            if olid in wanted:
                books.setdefault(olid, []).append(
                    SeriesBook(
                        key=doc["key"],
                        title=doc.get("title") or "",
                        position=positions[index] if index < len(positions) else "",
                        cover_id=doc.get("cover_i"),
                        authors=tuple(doc.get("author_name") or []),
                        first_publish_year=doc.get("first_publish_year"),
                    )
                )
    return {olid: sorted(series_books, key=_sort_key) for olid, series_books in books.items()}


get_series_books = async_bridge.wrap(get_series_books_async)


def primary_series(doc: Any) -> tuple[str, str | None, str | None] | None:
    """A Solr work's first series as (key, name, position), from a search page's doc or a raw Solr one."""
    if doc.get("series"):
        edge = doc["series"][0]
        return edge["series"]["key"], edge["series"].get("name"), edge.get("position")
    if doc.get("series_key"):
        return doc["series_key"][0], (doc.get("series_name") or [None])[0], (doc.get("series_position") or [None])[0]
    return None


async def get_series_totals_async(docs: Iterable[Any]) -> dict[str, int]:
    """Each series' total, keyed by OLID, for the series that one page of Solr works shows."""
    olids = {series_olid(series[0]) for doc in docs if (series := primary_series(doc))}
    books = await get_series_books_async(olids)
    return {olid: total for olid, series_books in books.items() if (total := series_total(series_books))}


get_series_totals = async_bridge.wrap(get_series_totals_async)


def get_work_series(work: Work | None) -> list[WorkSeries]:
    """Every series a work is in, first one first, each with the series' books."""
    edges = [edge for edge in (work and work.get("series")) or [] if edge.get("series") and edge["series"].get("key")]
    if not work or not edges:
        return []
    books = get_series_books(series_olid(edge["series"]["key"]) for edge in edges)
    series = []
    for edge in edges:
        olid = series_olid(edge["series"]["key"])
        series_books = books.get(olid, [])
        series.append(
            WorkSeries(
                edge=SeriesEdge(olid, edge["series"].get("name") or olid, edge.get("position"), series_total(series_books)),
                books=series_books,
                work_key=work.key,
            )
        )
    return series
