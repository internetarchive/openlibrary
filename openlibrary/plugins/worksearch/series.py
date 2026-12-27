"""A book's place in its series, for the chip above its title: "#3 of 7 in Harry Potter"."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx2

from openlibrary.core.helpers import urlsafe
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


async def get_series_positions_async(olids: Iterable[str]) -> dict[str, list[str]]:
    """The positions of each series' books, from one Solr query.

    A series Solr has no books for is left out, and so is every series when the query fails or
    matches more books than it returns: the chips then show a book's place without the series' total.
    """
    olids = sorted({olid for olid in olids if re.fullmatch(r"OL\d+L", olid)})
    if not olids:
        return {}
    try:
        result = await get_solr().select_async(
            f"series_key:({' OR '.join(olids)})",
            fields=["key", "series_key", "series_position"],
            rows=min(len(olids) * MAX_BOOKS_PER_SERIES, MAX_BOOKS_PER_QUERY),
            request_label="SERIES_BOOKS",
        )
    except httpx2.HTTPError, KeyError, ValueError:
        logger.warning("Series books lookup failed for %s", olids, exc_info=True)
        return {}
    # The books left out could be in any of the series, and the rest can still run unbroken from 1.
    if result.num_found > len(result.docs):
        return {}
    wanted = set(olids)
    positions: dict[str, list[str]] = {}
    for doc in result["docs"]:
        doc_positions = doc.get("series_position") or []
        for index, olid in enumerate(doc.get("series_key") or []):
            if olid in wanted:
                positions.setdefault(olid, []).append(doc_positions[index] if index < len(doc_positions) else "")
    return positions


get_series_positions = async_bridge.wrap(get_series_positions_async)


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


def get_work_series(work: Work | None) -> list[SeriesEdge]:
    """Every series a work is in, first one first, each with its total."""
    edges = [edge for edge in (work and work.get("series")) or [] if edge.get("series") and edge["series"].get("key")]
    if not edges:
        return []
    positions = get_series_positions(series_olid(edge["series"]["key"]) for edge in edges)
    series = []
    for edge in edges:
        olid = series_olid(edge["series"]["key"])
        series.append(SeriesEdge(olid, edge["series"].get("name") or olid, edge.get("position"), series_total(positions.get(olid, []))))
    return series
