"""What the list page (`/people/<user>/lists/OL…L`) shows, worked out for its template.

A list is read as a small publication: who made it, why, and the books. So
besides the page of rows this gathers two things about the whole list: which
books can be read here, and how far the reader is through it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from math import ceil
from typing import TYPE_CHECKING, Literal

import web

import openlibrary.core.helpers as h
from infogami.utils.view import format as format_markdown
from openlibrary.accounts import get_current_user
from openlibrary.book_providers import EbookAccess
from openlibrary.core.bookshelves import Bookshelves
from openlibrary.core.reading_state import ReadingState, get_reading_state_sync
from openlibrary.i18n import gettext as _
from openlibrary.plugins.upstream.mybooks import shelf_button_for
from openlibrary.plugins.upstream.utils import commify_list, get_coverstore_public_url
from openlibrary.plugins.worksearch.code import sort_menu
from openlibrary.plugins.worksearch.schemes.works import get_fulltext_min
from openlibrary.plugins.worksearch.search import get_solr
from openlibrary.utils import extract_numeric_id_from_olid
from openlibrary.utils.request_context import site

if TYPE_CHECKING:
    from infogami.infobase.client import Thing
    from openlibrary.core.lists.model import List
    from openlibrary.core.lists.model import Seed as ListSeed
    from openlibrary.plugins.openlibrary.lists import ResolvedListItem
    from openlibrary.plugins.worksearch.sort_menu import SortMenu

Layout = Literal["details", "grid"]

PAGE_SIZES: dict[Layout, int] = {"details": 50, "grid": 100}
MORE_LISTS = 5

WANT_TO_READ = Bookshelves.PRESET_BOOKSHELVES["Want to Read"]
ALREADY_READ = Bookshelves.PRESET_BOOKSHELVES["Already Read"]


@dataclass
class ListRow:
    """One entry of the list: a book, or an author or subject the curator added."""

    seed_key: str
    kind: Literal["book", "author", "subject"]
    title: str
    url: str
    cover_url: str = ""
    byline: str = ""
    year: int | None = None
    notes_html: str = ""
    cta_html: str = ""
    shelf_html: str = ""
    shelf_overlay_html: str = ""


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
class OwnerList:
    name: str
    url: str
    count: int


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
    updated: str
    progress: Progress | None
    readable_count: int
    readable_only: bool
    layout: Layout
    sort_menu: SortMenu | None
    rows: list[ListRow]
    page: int
    total_pages: int
    more_lists: list[OwnerList] = field(default_factory=list)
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
    docs = get_solr().get_many(book_keys, fields=["key", "ebook_access"])
    return {doc["key"]: doc for doc in docs}


def _cover_url(cover_id: int | None, size: str = "M") -> str:
    return f"{get_coverstore_public_url()}/b/id/{cover_id}-{size}.jpg" if cover_id and cover_id > 0 else ""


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


def _notes_html(seed: ListSeed) -> str:
    return h.sanitize(str(format_markdown(seed.notes))) if seed.notes else ""


def _book_row(item: ResolvedListItem, states: dict[str, ReadingState] | None, layout: Layout) -> ListRow:
    seed, doc = item.seed, item.doc
    loan_doc: dict | Thing | None
    if isinstance(doc, dict):
        title = doc.get("title") or seed.key
        url = f"{doc['key']}/{h.urlsafe(title)}"
        # Solr repeats a name when a work credits the same author twice.
        authors = list(dict.fromkeys(doc.get("author_name") or []))
        cover_url = _cover_url(doc.get("cover_i"))
        year = doc.get("first_publish_year")
        work_key = doc["key"]
        editions = doc.get("editions") or []
        if isinstance(editions, dict):
            editions = editions.get("docs") or []
        # The Solr edition is the copy that would be read, so the button describes it.
        loan_doc = editions[0] if editions else doc
    else:
        title = seed.title
        url = seed.url
        authors = list(dict.fromkeys(author.name for author in doc.get_authors() if author.name)) if doc else []
        cover = seed.get_cover()
        cover_url = cover.url("M") if cover else ""
        year = None
        work_key = doc.key if doc else None
        loan_doc = doc

    cta_html = ""
    if loan_doc:
        loan_doc["availability"] = loan_doc.get("availability") or item.availability or {}
        macros = web.template.Template.globals["macros"]
        cta_html = str(macros.LoanStatus(loan_doc, work_key=work_key, cta_size="small"))

    grid = layout == "grid"
    return ListRow(
        seed_key=seed.key,
        kind="book",
        title=title,
        url=url,
        cover_url=cover_url,
        byline=commify_list(authors) if authors else "",
        year=year,
        notes_html=_notes_html(seed),
        cta_html="" if grid else cta_html,
        shelf_html=shelf_button_for(doc, variant="outline", reading_states=states) if doc and not grid else "",
        shelf_overlay_html=shelf_button_for(doc, variant="icon", reading_states=states, slot="overlay") if doc and grid else "",
    )


def _other_row(seed: ListSeed) -> ListRow:
    cover = seed.get_cover()
    is_author = seed.type == "author"
    return ListRow(
        seed_key=seed.key,
        kind="author" if is_author else "subject",
        # A subject seed's key is its only name: "place:new_york" reads as "new york".
        title=seed.title if is_author else seed.key.split(":", 1)[-1].replace("_", " "),
        url=seed.url,
        cover_url=cover.url("M") if cover else "",
        notes_html=_notes_html(seed),
    )


def _readable_keys(summary: dict[str, dict]) -> set[str]:
    """The books a reader can open here, by the same measure as search's readable filter."""
    floor = EbookAccess.from_solr_str(get_fulltext_min())
    return {key for key, doc in summary.items() if doc.get("ebook_access") and EbookAccess.from_solr_str(doc["ebook_access"]) >= floor}


def _more_lists(lst: List, owner) -> list[OwnerList]:
    others = [other for other in owner.get_lists() if other.key != lst.key]
    return [OwnerList(name=other.name or _("Untitled list"), url=other.url(), count=len(other.seeds or [])) for other in others[:MORE_LISTS]]


def build_list_page(lst: List, sort: str | None, page: int, layout: str | None, readable_only: bool = False) -> ListPage:
    """`page` counts from zero; an unknown `layout` falls back to the default."""
    from openlibrary.plugins.openlibrary.lists import _resolve_list_view_items, sort_list_seeds

    layout_: Layout = "grid" if layout == "grid" else "details"

    all_seeds = lst.get_seeds(resolve_redirects=True)
    book_seeds = [seed for seed in all_seeds if _is_book(seed.key)]
    summary = _list_summary([seed.key for seed in book_seeds])
    readable = _readable_keys(summary)

    seeds = sort_list_seeds(all_seeds, sort)
    if readable_only:
        seeds = [seed for seed in seeds if seed.key in readable]

    page_size = PAGE_SIZES[layout_]
    total_pages = max(1, ceil(len(seeds) / page_size))
    page = min(page, total_pages - 1)
    items = _resolve_list_view_items(seeds[page * page_size : (page + 1) * page_size])

    user = get_current_user()
    states: dict[str, ReadingState] | None = None
    progress = None
    if user:
        work_keys = set(_work_keys_of(book_seeds).values())
        states = _reading_states(user.key.split("/")[-1], work_keys)
        progress = _progress(work_keys, states)

    owner = lst.get_owner()

    return ListPage(
        key=lst.key,
        name=lst.name or _("Untitled list"),
        description_html=h.sanitize(str(format_markdown(lst.description))) if lst.description else "",
        owner_name=(owner and (owner.displayname or owner.key.split("/")[-1])) or "",
        owner_url=owner.key if owner else "",
        is_owner=bool(user and owner and user.key == owner.key),
        book_count=len(book_seeds),
        seed_count=len(all_seeds),
        updated=h.datestr(lst.last_modified) if lst.last_modified else "",
        progress=progress,
        readable_count=len(readable),
        readable_only=readable_only,
        layout=layout_,
        sort_menu=sort_menu(sort, default_sort="index", scheme="lists_seeds"),
        rows=[_book_row(item, states, layout_) if _is_book(item.seed.key) else _other_row(item.seed) for item in items],
        page=page + 1,
        total_pages=total_pages,
        more_lists=_more_lists(lst, owner) if owner else [],
        more_lists_url=f"{owner.key}/lists" if owner else "",
        edit_url=lst.url("/edit"),
        history_url=lst.url(m="history"),
    )
