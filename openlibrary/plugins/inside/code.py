from math import ceil
from typing import TYPE_CHECKING, Any

from openlibrary.core.fulltext import (
    all_words_query,
    fulltext_page,
    is_auto_phrased_query,
    phrase_query,
    search_error_label,
)
from openlibrary.core.helpers import commify
from openlibrary.core.jinja import render_jinja_template
from openlibrary.plugins.worksearch.results import build_fulltext_hits

if TYPE_CHECKING:
    from openlibrary.accounts.model import User
    from openlibrary.core.reading_state import ReadingState
    from openlibrary.fastapi.search import InsideNav, SearchNav

RESULTS_PER_PAGE = 20


def empty_reason(query: str, rows: list, total: int, filtered: bool) -> str | None:
    """Why the page is empty, or None when it has rows.
    `total` counts hits the page never rendered, so an empty page always needs a reason.

    >>> empty_reason("dune", [], 0, filtered=False)
    'no_matches'
    >>> empty_reason("dune", [], 4312, filtered=True)
    'filtered_out'
    >>> empty_reason("dune", [], 4312, filtered=False)
    'past_end'
    >>> empty_reason("dune", ["row"], 4312, filtered=True) is None
    True
    >>> empty_reason("", [], 0, filtered=False) is None
    True
    """
    if not query or rows:
        return None
    if not total:
        return "no_matches"
    return "filtered_out" if filtered else "past_end"


def hit_editions(data: dict) -> list[Any]:
    """The OL editions behind an FTS response's hits: the page's one reading-state lookup."""
    return [row.edition for row in fulltext_page(data)[0] if row.edition]


def render_inside_body(
    *,
    nav: SearchNav,
    inside_nav: InsideNav,
    query: str,
    page: int,
    language: tuple[str, str] | None,
    readable: bool,
    phrase: bool,
    data: dict,
    reading_states: dict[str, ReadingState],
    user: User | None,
    debug: bool = False,
) -> str:
    """Render /search/inside's page body from an FTS response, for either server.

    `phrase` is what the request asked for; a query that fell back to its loose
    words renders as all-words, and its snippets search for those words.
    """
    rows, total = fulltext_page(data)
    used_fallback = bool(data.get("all_words_fallback"))
    page_phrase = phrase and not used_fallback
    snippet_phrase = phrase_query(query) if page_phrase else all_words_query(query)

    return render_jinja_template(
        "search/inside.html.jinja",
        nav=nav,
        inside_nav=inside_nav,
        q=query,
        page=page,
        results_per_page=RESULTS_PER_PAGE,
        hits=build_fulltext_hits(rows, user=user, reading_states=reading_states, include_dropper=True, debug=debug) if rows else [],
        snippet_phrase=snippet_phrase,
        total=total,
        commified_total=commify(total),
        range_start=(page - 1) * RESULTS_PER_PAGE + 1,
        total_pages=ceil(total / RESULTS_PER_PAGE),
        language=language,
        readable=readable,
        was_auto_phrased=phrase and not used_fallback and is_auto_phrased_query(query),
        used_fallback=used_fallback,
        opted_out=not phrase and is_auto_phrased_query(query),
        error=search_error_label(data.get("error")),
        empty_reason=empty_reason(query, rows, total, filtered=readable or bool(language)),
    )
