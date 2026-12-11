"""What the list page (`/people/<user>/lists/OL…L`) shows, worked out for its template.

A list is read as a small publication: who made it, why, and the books. So
besides the page of rows this gathers two things about the whole list: which
books can be read here, and how far the reader is through it.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from math import ceil
from typing import TYPE_CHECKING, Literal

import httpx
import web

import openlibrary.core.helpers as h
from infogami.utils.view import format as format_markdown
from openlibrary.accounts import get_current_user
from openlibrary.book_providers import EbookAccess, get_cover_url
from openlibrary.core.bookshelves import Bookshelves
from openlibrary.core.lending import get_lending_state
from openlibrary.core.lists.model import count_seeds
from openlibrary.core.reading_state import ReadingState, get_reading_state_sync
from openlibrary.i18n import gettext as _
from openlibrary.i18n import ungettext
from openlibrary.plugins.openlibrary.lists_landing import build_cards
from openlibrary.plugins.upstream.mybooks import shelf_button_for
from openlibrary.plugins.upstream.utils import commify_list, convert_iso_to_marc, get_coverstore_public_url, get_language_name, strip_accents
from openlibrary.plugins.worksearch.code import sort_menu
from openlibrary.plugins.worksearch.schemes.works import get_fulltext_min
from openlibrary.plugins.worksearch.search import get_solr
from openlibrary.utils import extract_numeric_id_from_olid
from openlibrary.utils.request_context import req_context, site

if TYPE_CHECKING:
    from datetime import datetime

    from infogami.infobase.client import Thing
    from openlibrary.core.lists.model import List, SeedCounts
    from openlibrary.core.lists.model import Seed as ListSeed
    from openlibrary.plugins.openlibrary.lists import ResolvedListItem
    from openlibrary.plugins.openlibrary.lists_landing import ListCard
    from openlibrary.plugins.worksearch.sort_menu import SortMenu

logger = logging.getLogger("openlibrary.lists")

Layout = Literal["details", "grid"]

# Not search's "LBL": a list opens as covers, search results as rows. Also written by list_page.js.
LAYOUT_COOKIE = "LIST_VIEW"

PAGE_SIZES: dict[Layout, int] = {"details": 50, "grid": 100}
MORE_LISTS = 4

# Past this, a date makes a finished list look abandoned.
UPDATED_MAX_DAYS = 90
MAX_ROW_AUTHORS = 9

# get_lending_state() values for a copy that can be opened or borrowed now.
READABLE_NOW = frozenset({"open", "borrowable", "partner"})

WANT_TO_READ = Bookshelves.PRESET_BOOKSHELVES["Want to Read"]
ALREADY_READ = Bookshelves.PRESET_BOOKSHELVES["Already Read"]


@dataclass
class ListRow:
    """One entry of the list: a book, or an author or subject the curator added."""

    kind: Literal["book", "author", "subject"]
    title: str
    url: str
    cover_url: str = ""
    byline: str = ""
    byline_html: str = ""
    year: int | None = None
    notes_html: str = ""
    cta_html: str = ""
    cta_note: str = ""
    shelf_html: str = ""
    shelf_overlay_html: str = ""
    work_count: int | None = None  # authors only, like `lifespan`
    lifespan: str = ""


@dataclass
class Progress:
    """How much of the list the signed-in reader has shelved."""

    read: int
    want: int
    total: int

    @property
    def percent(self) -> int:
        return round(100 * self.read / self.total) if self.total else 0


@dataclass
class ListPage:
    key: str
    name: str
    description_html: str
    owner_name: str
    owner_url: str
    is_owner: bool
    book_count: int
    seed_count: int
    seed_counts: SeedCounts
    updated: str
    progress: Progress | None
    readable_count: int
    all_readable: bool  # every book; authors and subjects don't count against it
    readable_only: bool
    layout: Layout
    sort_menu: SortMenu | None
    rows: list[ListRow]  # the books
    authors: list[ListRow]
    subjects: list[ListRow]
    sectioned: bool  # the list has books and something else, so each kind gets a heading
    page_sizes: dict[Layout, int]
    page: int
    total_pages: int
    first_index: int
    more_lists: list[ListCard] = field(default_factory=list)
    owner_list_count: int = 0  # includes this list; stops at 100, the most get_lists() returns
    more_lists_url: str = ""
    edit_url: str = ""
    history_url: str = ""


def _is_book(key: str) -> bool:
    return key.startswith(("/works/", "/books/"))


def _list_summary(book_keys: list[str]) -> dict[str, dict]:
    """Solr's `ebook_access` for every book on the list, in one request.

    The rows only resolve the page being shown; the filter counts describe the whole list.
    """
    if not book_keys:
        return {}
    try:
        docs = get_solr().get_many(book_keys, fields=["key", "ebook_access"])
    except httpx.HTTPError:
        logger.warning("List page: book summary unavailable", exc_info=True)
        return {}
    return {doc["key"]: doc for doc in docs}


def _full_title(doc: dict | Thing) -> str:
    title = doc.get("title") or ""
    return f"{title}: {doc['subtitle']}" if title and doc.get("subtitle") else title


def _copy_note(copy: dict, stands_in: bool) -> str:
    """What to say under the button about the copy it opens, when the row does not already say it.

    A copy standing in for the listed edition is always named. The copy picked for a
    listed work is named only when it is not in the reader's language.
    """
    lang = req_context.get().lang or "en"
    site_language = convert_iso_to_marc(lang) or "eng"
    languages = copy.get("language") or []
    if not stands_in and (not languages or site_language in languages):
        return ""
    if not languages:
        return _("Available in another edition")
    code = site_language if site_language in languages else languages[0]
    return _("Available in %(language)s", language=get_language_name(f"/languages/{code}", lang))


def _byline_html(authors: list[tuple[str, str]], book_url: str) -> str:
    """The authors as links, each `(name, url)`; past MAX_ROW_AUTHORS the rest are counted and link to the book."""
    links = [f'<a href="{web.websafe(url)}">{web.websafe(name)}</a>' if url else str(web.websafe(name)) for name, url in authors[:MAX_ROW_AUTHORS]]
    if rest := len(authors) - len(links):
        links.append(f'<a href="{web.websafe(book_url)}">{web.websafe(ungettext("%(n)s other", "%(n)s others", rest, n=rest))}</a>')
    return commify_list(links) if links else ""


def _work_keys_of(seeds: list[ListSeed]) -> dict[str, str]:
    """Seed key -> work key for the books on the list; an edition with no work is left out."""
    work_keys = {seed.key: seed.key for seed in seeds if seed.key.startswith("/works/")}
    if edition_keys := [seed.key for seed in seeds if seed.key.startswith("/books/")]:
        for edition in site.get().get_many(edition_keys):
            if edition.get("works"):
                work_keys[edition.key] = edition.works[0].key
    return work_keys


def _reading_states(username: str, work_keys: set[str]) -> dict[str, ReadingState]:
    by_id = {int(extract_numeric_id_from_olid(key)): key for key in work_keys}
    return {by_id[work_id]: state for work_id, state in get_reading_state_sync(username, list(by_id)).items()}


def _progress(work_keys: set[str], states: dict[str, ReadingState]) -> Progress | None:
    shelves = [state["shelf"] if (state := states.get(key)) else None for key in work_keys]
    # Nothing read yet is nothing to report.
    if ALREADY_READ not in shelves:
        return None
    return Progress(read=shelves.count(ALREADY_READ), want=shelves.count(WANT_TO_READ), total=len(work_keys))


def _updated(last_modified: datetime | None) -> str:
    if not last_modified or h.days_since(last_modified) > UPDATED_MAX_DAYS:
        return ""
    return h.datestr(last_modified)


def _notes_html(seed: ListSeed) -> str:
    return h.sanitize(str(format_markdown(seed.notes))) if seed.notes else ""


def _book_row(item: ResolvedListItem, states: dict[str, ReadingState] | None, layout: Layout) -> ListRow:
    seed, doc = item.seed, item.doc
    loan_doc: dict | Thing | None
    if isinstance(doc, dict):
        work_url = f"{doc['key']}/{h.urlsafe(doc.get('title') or '-')}"
        # Solr repeats an author when a work credits them twice.
        author_keys = doc.get("author_key") or []
        authors = list(dict.fromkeys((name, f"/authors/{author_keys[i]}" if i < len(author_keys) else "") for i, name in enumerate(doc.get("author_name") or [])))
        year = doc.get("first_publish_year")
        work_key = doc["key"]
        editions = doc.get("editions") or []
        if isinstance(editions, dict):
            editions = editions.get("docs") or []
        # The curator added the work, so the row names and links to the work. Solr's
        # edition is only the copy that would be read, which the button describes.
        loan_doc = editions[0] if editions else doc
        title = _full_title(doc) or seed.key
        url = work_url
    else:
        title = (doc and _full_title(doc)) or seed.title
        url = work_url = seed.url
        credited = doc.get_authors() if doc else []
        if doc and doc.key.startswith("/books/") and doc.get("works"):
            credited = doc.works[0].get_authors() or credited
        authors = list(dict.fromkeys((author.name, author.key) for author in credited if author.name))
        year = None
        work_key = doc.key if doc else None
        loan_doc = doc

    cta_html = cta_note = ""
    if loan_doc:
        loan_doc["availability"] = loan_doc.get("availability") or item.availability or {}
        if isinstance(loan_doc, dict):
            if loan_doc is not doc and get_lending_state(loan_doc) in READABLE_NOW:
                cta_note = _copy_note(loan_doc, stands_in=False)
        elif (other := item.other_edition) and doc and get_lending_state(loan_doc) not in READABLE_NOW and get_lending_state(other) in READABLE_NOW:
            # The listed edition can't be read here but another edition of the book can: offer that, and say so.
            loan_doc, work_key = other, doc["works"][0].key
            cta_note = _copy_note(other, stands_in=True)
        macros = web.template.Template.globals["macros"]
        cta_html = str(macros.LoanStatus(loan_doc, work_key=work_key, cta_size="small", show_learn_more=False)).strip()

    # After availability is on the doc: a book with a scan but no uploaded cover shows the scan's.
    if isinstance(doc, dict) and isinstance(loan_doc, dict):
        if (cover_id := doc.get("cover_i")) and cover_id > 0:
            cover_url = f"{get_coverstore_public_url()}/b/id/{cover_id}-M.jpg"
        else:
            cover_url = get_cover_url(loan_doc) or ""
    else:
        cover = seed.get_cover()
        cover_url = cover.url("M") if cover else ""

    grid = layout == "grid"
    return ListRow(
        kind="book",
        title=title,
        url=url,
        cover_url=cover_url,
        byline=commify_list([name for name, _url in authors]) if authors else "",
        byline_html=_byline_html(authors, work_url),
        year=year,
        notes_html=_notes_html(seed),
        cta_html="" if grid else cta_html,
        cta_note="" if grid else cta_note,
        shelf_html=shelf_button_for(doc, variant="outline", reading_states=states) if doc and not grid else "",
        shelf_overlay_html=shelf_button_for(doc, variant="icon", reading_states=states, slot="overlay") if doc and grid else "",
    )


def _lifespan(author: Thing) -> str:
    """The years out of an author's dates, which are free text ("21 October 1929", "c. 1564")."""
    birth, death = (re.search(r"\b\d{4}\b", str(author.get(name) or "")) for name in ("birth_date", "death_date"))
    if birth and death:
        return f"{birth[0]}\u2013{death[0]}"
    if birth:
        return _("Born %(year)s", year=birth[0])
    return _("Died %(year)s", year=death[0]) if death else ""


def _author_work_counts(keys: list[str]) -> dict[str, int]:
    if not keys:
        return {}
    try:
        docs = get_solr().get_many(keys, fields=["key", "work_count"])
    except httpx.HTTPError:
        logger.warning("List page: author work counts unavailable", exc_info=True)
        return {}
    return {doc["key"]: doc["work_count"] for doc in docs if doc.get("work_count")}


def _author_rows(seeds: list[ListSeed]) -> list[ListRow]:
    work_counts = _author_work_counts([seed.key for seed in seeds])
    rows = []
    for seed in seeds:
        photo = seed.get_cover()
        rows.append(
            ListRow(
                kind="author",
                title=seed.title,
                url=seed.url,
                cover_url=photo.url("M") if photo else "",
                notes_html=_notes_html(seed),
                shelf_html=shelf_button_for(seed.document, variant="outline", reading_states={}),
                work_count=work_counts.get(seed.key),
                lifespan=_lifespan(seed.document),
            )
        )
    return rows


def _readable_keys(summary: dict[str, dict]) -> set[str]:
    """The books a reader can open here, by the same measure as search's readable filter."""
    floor = EbookAccess.from_solr_str(get_fulltext_min())
    return {key for key, doc in summary.items() if doc.get("ebook_access") and EbookAccess.from_solr_str(doc["ebook_access"]) >= floor}


def _more_lists(lst: List, owner_lists: list[List]) -> list[ListCard]:
    """The owner's most recently changed other lists; an empty one has nothing to show in a row."""
    others = [other for other in owner_lists if other.key != lst.key and other.seeds]
    cards = build_cards(others[:MORE_LISTS])
    for card in cards:
        card["name"] = card["name"] or _("Untitled list")
    return cards


def _layout(chosen: str | None, seeds: list[ListSeed]) -> Layout:
    """The reader's choice, or covers unless the curator wrote notes, which only the rows show."""
    if chosen == "grid":
        return "grid"
    if chosen == "details" or any(seed.notes for seed in seeds):
        return "details"
    return "grid"


def build_list_page(lst: List, sort: str | None, page: int, layout: str | None, readable_only: bool = False) -> ListPage:
    """`page` counts from zero; an unknown `layout` falls back to the default."""
    from openlibrary.plugins.openlibrary.lists import _resolve_list_view_items, sort_list_seeds

    all_seeds = lst.get_seeds(resolve_redirects=True)
    layout_ = _layout(layout, all_seeds)
    book_seeds = [seed for seed in all_seeds if _is_book(seed.key)]
    summary = _list_summary([seed.key for seed in book_seeds])
    readable = _readable_keys(summary)

    all_readable = bool(book_seeds) and all(seed.key in readable for seed in book_seeds)

    # The page has no toggle to undo the filter when every book is readable.
    readable_only = readable_only and not all_readable

    sorted_seeds = sort_list_seeds(all_seeds, sort)
    books = [seed for seed in sorted_seeds if _is_book(seed.key) and (not readable_only or seed.key in readable)]
    others = [] if readable_only else [seed for seed in sorted_seeds if not _is_book(seed.key)]
    if sort == "title":
        others.sort(key=lambda seed: strip_accents(str(seed.title)).casefold())

    # Only books are paged; the rest sit above the first page of them, or are paged if they are all there is.
    page_size = PAGE_SIZES[layout_]
    paged = books or others
    total_pages = max(1, ceil(len(paged) / page_size))
    page = min(page, total_pages - 1)
    start, end = page * page_size, (page + 1) * page_size
    items = _resolve_list_view_items(books[start:end])
    if not books:
        others = others[start:end]
    elif page:
        others = []

    user = get_current_user()
    states: dict[str, ReadingState] | None = None
    progress = None
    if user:
        work_keys = set(_work_keys_of(book_seeds).values())
        states = _reading_states(user.key.split("/")[-1], work_keys)
        progress = _progress(work_keys, states)

    owner = lst.get_owner()
    owner_lists = owner.get_lists() if owner else []

    return ListPage(
        key=lst.key,
        name=lst.name or _("Untitled list"),
        description_html=h.sanitize(str(format_markdown(lst.description))) if lst.description else "",
        owner_name=(owner and (owner.displayname or owner.key.split("/")[-1])) or "",
        owner_url=owner.key if owner else "",
        is_owner=bool(user and owner and user.key == owner.key),
        book_count=len(book_seeds),
        seed_count=len(all_seeds),
        seed_counts=count_seeds(seed.key for seed in all_seeds),
        updated=_updated(lst.last_modified),
        progress=progress,
        readable_count=len(readable),
        all_readable=all_readable,
        readable_only=readable_only,
        layout=layout_,
        sort_menu=sort_menu(sort, default_sort="index", scheme="lists_seeds"),
        page_sizes=PAGE_SIZES,
        rows=[_book_row(item, states, layout_) for item in items],
        authors=_author_rows([seed for seed in others if seed.type == "author"]),
        # A subject seed's key is its only name: "place:new_york" reads as "new york".
        subjects=[ListRow(kind="subject", title=seed.key.split(":", 1)[-1].replace("_", " "), url=seed.url) for seed in others if seed.type != "author"],
        sectioned=0 < len(book_seeds) < len(all_seeds),
        page=page + 1,
        total_pages=total_pages,
        first_index=page * page_size,
        more_lists=_more_lists(lst, owner_lists),
        owner_list_count=len(owner_lists),
        more_lists_url=f"{owner.key}/lists" if owner else "",
        edit_url=lst.url("/edit"),
        history_url=lst.url(m="history"),
    )
