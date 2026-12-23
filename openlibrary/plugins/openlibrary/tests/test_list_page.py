from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from openlibrary.plugins.openlibrary import list_page
from openlibrary.plugins.openlibrary.list_page import ALREADY_READ, WANT_TO_READ, Progress, build_list_page
from openlibrary.utils.request_context import RequestContextVars, req_context


def _seed(key, title="", last_update=0):
    kind = "work" if key.startswith("/works/") else "edition" if key.startswith("/books/") else "subject"
    return SimpleNamespace(key=key, type=kind, title=title or key, url=key, last_update=last_update, notes=None, get_cover=lambda: None)


def _list(seeds, owner=None):
    return SimpleNamespace(
        key="/people/reader/lists/OL1L",
        name="A list",
        description=None,
        last_modified=datetime(2026, 7, 3),
        get_seeds=Mock(return_value=seeds),
        get_owner=Mock(return_value=owner),
        url=lambda suffix="", **params: "/people/reader/lists/OL1L" + suffix,
    )


@pytest.fixture
def page(monkeypatch):
    """`build_list_page` with Solr, the database and the request stubbed out.

    Returns a function that builds the page and the mock that received the page's seeds.
    """
    resolve = Mock(return_value=[])
    summary: dict[str, dict] = {}
    state = SimpleNamespace(user=None, shelves={})
    monkeypatch.setattr(list_page, "_list_summary", lambda keys: summary)
    monkeypatch.setattr(list_page, "get_current_user", lambda: state.user)
    monkeypatch.setattr(list_page, "_reading_states", lambda username, work_keys: {key: {"shelf": shelf} for key, shelf in state.shelves.items()})
    monkeypatch.setattr(list_page, "sort_menu", lambda *args, **kwargs: None)
    monkeypatch.setattr(list_page, "get_fulltext_min", lambda: "borrowable")

    def build(lst, sort=None, page=0, layout=None, readable_only=False):
        with patch("openlibrary.plugins.openlibrary.lists._resolve_list_view_items", resolve):
            return build_list_page(lst, sort=sort, page=page, layout=layout, readable_only=readable_only)

    return SimpleNamespace(build=build, resolve=resolve, summary=summary, state=state)


def _resolved_keys(page):
    return [seed.key for seed in page.resolve.call_args.args[0]]


def test_only_the_requested_page_is_resolved(page):
    seeds = [_seed(f"/works/OL{i}W") for i in range(120)]

    view = page.build(_list(seeds), page=1, layout="details")

    assert _resolved_keys(page) == [seed.key for seed in seeds[50:100]]
    assert (view.page, view.total_pages) == (2, 3)


def test_covers_show_a_hundred_to_a_page(page):
    seeds = [_seed(f"/works/OL{i}W") for i in range(120)]

    view = page.build(_list(seeds), layout="grid")

    assert len(_resolved_keys(page)) == 100
    assert view.layout == "grid"
    assert view.total_pages == 2


def test_macros_in_patron_text_stay_plain_text(page):
    seed = _seed("/works/OL1W")
    seed.notes = "{{NoSuchMacro('note')}}"
    lst = _list([seed])
    lst.description = "{{NoSuchMacro('description')}}"

    view = page.build(lst, layout="details")

    assert "{{NoSuchMacro('description')}}" in view.description_html
    assert "{{NoSuchMacro('note')}}" in list_page._notes_html(seed)


@pytest.mark.parametrize(
    ("chosen", "notes", "expected"),
    [
        (None, None, "grid"),
        (None, "Why I loved it", "details"),
        ("bogus", None, "grid"),
        ("details", None, "details"),
        ("grid", "Why I loved it", "grid"),
    ],
)
def test_covers_unless_the_list_has_notes_or_the_reader_chose(page, chosen, notes, expected):
    seeds = [_seed(f"/works/OL{i}W") for i in range(120)]
    seeds[-1].notes = notes

    assert page.build(_list(seeds), layout=chosen).layout == expected


def test_a_page_past_the_end_shows_the_last_page(page):
    seeds = [_seed(f"/works/OL{i}W") for i in range(60)]

    view = page.build(_list(seeds), page=9, layout="details")

    assert _resolved_keys(page) == [seed.key for seed in seeds[50:]]
    assert view.page == 2


@pytest.mark.parametrize(
    ("sort", "expected_keys"),
    [
        ("added", [f"/works/OL{i}W" for i in range(19, -1, -1)]),
        ("title", [f"/works/OL{i}W" for i in range(15, 35)]),
    ],
)
def test_sort_is_applied_before_pagination(page, sort, expected_keys):
    # Rotated values, so each sort's second page differs from the unsorted slice and the reversed one.
    seeds = [_seed(f"/works/OL{i}W", title=f"Book {(i + 35) % 70:02d}", last_update=(i + 35) % 70) for i in range(70)]

    page.build(_list(seeds), sort=sort, page=1, layout="details")

    assert _resolved_keys(page) == expected_keys


ACCESS = {
    "/works/OL1W": {"ebook_access": "public"},
    "/works/OL2W": {"ebook_access": "borrowable"},
    "/books/OL3M": {"ebook_access": "public"},
    "/works/OL4W": {"ebook_access": "no_ebook"},
    "/works/OL5W": {"ebook_access": "printdisabled"},
}
ACCESS_SEEDS = ["/works/OL1W", "/works/OL2W", "/books/OL3M", "subject:rivers", "/works/OL4W", "/works/OL5W"]


def test_readable_only_keeps_free_and_borrowable_books_and_counts_the_whole_list(page):
    page.summary.update(ACCESS)

    view = page.build(_list([_seed(key) for key in ACCESS_SEEDS]), readable_only=True)

    assert _resolved_keys(page) == ["/works/OL1W", "/works/OL2W", "/books/OL3M"]
    assert (view.book_count, view.seed_count, view.readable_count) == (5, 6, 3)
    assert view.readable_only is True


def test_print_disabled_readers_can_also_read_print_disabled_books(page, monkeypatch):
    monkeypatch.setattr(list_page, "get_fulltext_min", lambda: "printdisabled")
    page.summary.update(ACCESS)

    view = page.build(_list([_seed(key) for key in ACCESS_SEEDS]), readable_only=True)

    assert _resolved_keys(page) == ["/works/OL1W", "/works/OL2W", "/books/OL3M", "/works/OL5W"]
    assert view.readable_count == 4


def test_the_whole_list_shows_until_readable_only_is_asked_for(page):
    page.summary.update(ACCESS)

    view = page.build(_list([_seed(key) for key in ACCESS_SEEDS]))

    assert len(_resolved_keys(page)) == 5
    assert (view.readable_only, view.readable_count) == (False, 3)
    assert view.all_readable is False


def test_a_list_whose_every_book_is_readable_says_so_and_ignores_the_filter(page):
    page.summary.update(ACCESS)

    view = page.build(_list([_seed("/works/OL1W"), _seed("/books/OL3M"), _seed("subject:rivers")]), readable_only=True)

    assert view.all_readable is True
    assert view.readable_only is False
    assert _resolved_keys(page) == ["/works/OL1W", "/books/OL3M"]
    assert [row.title for row in view.subjects] == ["rivers"]


def test_a_list_with_no_books_is_not_all_readable(page):
    assert page.build(_list([_seed("subject:rivers")])).all_readable is False


@pytest.mark.parametrize(("days", "shown"), [(1, True), (89, True), (91, False), (2000, False)])
def test_only_a_recent_update_is_dated(page, monkeypatch, days, shown):
    monkeypatch.setattr(list_page.h, "datestr", lambda then: "recently")
    lst = _list([_seed("/works/OL1W")])
    lst.last_modified = datetime.now() - timedelta(days=days)

    assert page.build(lst).updated == ("recently" if shown else "")


def test_signed_out_readers_get_no_progress(page):
    view = page.build(_list([_seed("/works/OL1W")]))

    assert view.progress is None
    assert view.is_owner is False


def test_progress_counts_the_readers_shelves_across_the_whole_list(page, monkeypatch):
    seeds = [_seed(f"/works/OL{i}W") for i in range(1, 121)]
    page.state.user = SimpleNamespace(key="/people/reader")
    page.state.shelves = {"/works/OL1W": ALREADY_READ, "/works/OL2W": ALREADY_READ, "/works/OL119W": WANT_TO_READ, "/works/OL120W": None}
    monkeypatch.setattr(list_page, "_work_keys_of", lambda book_seeds: {seed.key: seed.key for seed in book_seeds})

    view = page.build(_list(seeds))

    assert view.progress == Progress(read=2, want=1, total=120)
    assert view.progress.percent == 2


def test_no_progress_until_a_book_on_the_list_has_been_read(page, monkeypatch):
    seeds = [_seed("/works/OL1W"), _seed("/works/OL2W")]
    page.state.user = SimpleNamespace(key="/people/reader")
    page.state.shelves = {"/works/OL1W": WANT_TO_READ, "/works/OL2W": None}
    monkeypatch.setattr(list_page, "_work_keys_of", lambda book_seeds: {seed.key: seed.key for seed in book_seeds})

    view = page.build(_list(seeds))

    assert view.progress is None


def test_owner_sees_their_own_list_as_theirs(page, monkeypatch):
    owner = SimpleNamespace(key="/people/reader", displayname="Reader", get_lists=list)
    page.state.user = SimpleNamespace(key="/people/reader")
    monkeypatch.setattr(list_page, "_work_keys_of", lambda book_seeds: {})

    view = page.build(_list([_seed("/works/OL1W")], owner=owner))

    assert view.is_owner is True
    assert (view.owner_name, view.owner_url) == ("Reader", "/people/reader")
    assert view.more_lists_url == "/people/reader/lists"


def test_more_lists_leaves_out_this_one_and_empty_ones(page, monkeypatch):
    def other(n):
        return SimpleNamespace(key=f"/people/reader/lists/OL{n}L", name="" if n == 3 else f"List {n}", seeds=[] if n == 2 else [1] * n)

    monkeypatch.setattr(list_page, "build_cards", lambda lists: [{"key": lst.key, "name": lst.name, "item_count": len(lst.seeds)} for lst in lists])
    owner = SimpleNamespace(key="/people/reader", displayname="Reader", get_lists=lambda: [other(n) for n in range(1, 9)])

    view = page.build(_list([_seed("/works/OL1W")], owner=owner))

    assert [(card["name"], card["item_count"]) for card in view.more_lists] == [("Untitled list", 3), ("List 4", 4), ("List 5", 5), ("List 6", 6)]
    assert view.owner_list_count == 8


class _Thing(SimpleNamespace):
    """An Infogami document: attributes, plus the dict-style reads the row uses."""

    def get(self, name, default=None):
        return getattr(self, name, default)

    def __getitem__(self, name):
        return getattr(self, name)

    def __setitem__(self, name, value):
        setattr(self, name, value)


def _solr_item(doc, availability=None):
    return SimpleNamespace(seed=_seed(doc["key"]), doc=doc, availability=availability, other_edition=None)


def _edition_item(edition, other_edition=None, availability=None):
    seed = SimpleNamespace(key=edition.key, type="edition", title=edition.title, url=f"{edition.key}/{edition.title}", notes=None, get_cover=lambda: None)
    return SimpleNamespace(seed=seed, doc=edition, availability=availability, other_edition=other_edition)


OPEN = {"status": "open", "is_readable": True}


@pytest.fixture
def book_row(monkeypatch):
    monkeypatch.setattr(list_page, "shelf_button_for", lambda *args, **kwargs: "")
    monkeypatch.setattr(list_page, "get_coverstore_public_url", lambda: "//covers")
    monkeypatch.setattr("openlibrary.book_providers.get_coverstore_public_url", lambda: "//covers")
    monkeypatch.setitem(list_page.web.template.Template.globals, "macros", SimpleNamespace(LoanStatus=lambda doc, **kwargs: f"button for {doc['key']}"))
    monkeypatch.setattr(list_page, "convert_iso_to_marc", {"en": "eng"}.get)
    monkeypatch.setattr(list_page, "get_language_name", lambda key, lang: {"/languages/eng": "English", "/languages/ger": "German"}[key])
    token = req_context.set(RequestContextVars(x_forwarded_for=None, user_agent=None, lang="en", solr_editions=True, print_disabled=False))
    yield lambda item: list_page._book_row(item, None, "details")
    req_context.reset(token)


def test_a_work_on_the_list_is_named_and_linked_as_the_work_not_the_edition_solr_picked(book_row):
    doc = {
        "key": "/works/OL1W",
        "title": "Through the Looking-Glass",
        "subtitle": "And What Alice Found There",
        "cover_i": 7,
        "editions": {"docs": [{"key": "/books/OL2M", "title": "Alice im Spiegelland", "cover_i": 9}]},
    }

    row = book_row(_solr_item(doc))

    assert row.title == "Through the Looking-Glass: And What Alice Found There"
    assert row.url == "/works/OL1W/Through_the_Looking-Glass"
    assert row.cover_url == "//covers/b/id/7-M.jpg"


def test_a_work_with_no_cover_of_its_own_shows_its_readable_editions(book_row):
    doc = {"key": "/works/OL1W", "title": "Walden", "editions": {"docs": [{"key": "/books/OL2M", "title": "Walden", "cover_i": 9}]}}

    assert book_row(_solr_item(doc)).cover_url == "//covers/b/id/9-M.jpg"


def test_an_edition_on_the_list_is_named_and_linked_as_that_edition(book_row):
    author = SimpleNamespace(name="Henry David Thoreau", key="/authors/OL1A")
    work = SimpleNamespace(get_authors=lambda: [author])
    edition = _Thing(key="/books/OL2M", title="Walden", subtitle="A Fully Annotated Edition", works=[work], get_authors=list)
    cover = SimpleNamespace(url=lambda size: f"//covers/b/id/9-{size}.jpg")
    seed = SimpleNamespace(key="/books/OL2M", type="edition", title="Walden", url="/books/OL2M/Walden", notes=None, get_cover=lambda: cover)

    row = book_row(SimpleNamespace(seed=seed, doc=edition, availability=None, other_edition=None))

    assert row.title == "Walden: A Fully Annotated Edition"
    assert row.url == "/books/OL2M/Walden"
    assert row.byline_html == '<a href="/authors/OL1A">Henry David Thoreau</a>'
    assert row.cover_url == "//covers/b/id/9-M.jpg"


def test_a_row_links_each_author_once(book_row):
    doc = {
        "key": "/works/OL1W",
        "title": "Good Omens",
        "author_name": ["Terry Pratchett", "Neil <Gaiman>", "Terry Pratchett"],
        "author_key": ["OL1A", "OL2A", "OL1A"],
    }

    row = book_row(_solr_item(doc))

    assert row.byline == "Terry Pratchett and Neil <Gaiman>"
    assert row.byline_html == '<a href="/authors/OL1A">Terry Pratchett</a> and <a href="/authors/OL2A">Neil &lt;Gaiman&gt;</a>'


def test_authors_past_the_limit_are_counted(book_row):
    doc = {"key": "/works/OL1W", "title": "Anthology", "author_name": [f"Author {i}" for i in range(12)], "author_key": [f"OL{i}A" for i in range(12)]}

    row = book_row(_solr_item(doc))

    assert row.byline_html.count("/authors/") == 9
    assert '<a href="/works/OL1W/Anthology">3 others</a>' in row.byline_html


def test_a_scanned_book_with_no_uploaded_cover_shows_the_scan(book_row):
    doc = {"key": "/works/OL1W", "title": "Walden"}

    row = book_row(_solr_item(doc, availability={"identifier": "walden00thor"}))

    assert row.cover_url == "https://archive.org/download/walden00thor/page/cover_w180_h360.jpg"


def test_a_book_with_no_cover_anywhere_has_none(book_row):
    row = book_row(_solr_item({"key": "/works/OL1W", "title": "Walden"}))

    assert row.cover_url == ""


def _work_with_readable_edition(language):
    edition = {"key": "/books/OL2M", "title": "Alice im Spiegelland", "language": language, "availability": OPEN}
    return {"key": "/works/OL1W", "title": "Through the Looking-Glass", "editions": {"docs": [edition]}}


def test_a_work_whose_readable_copy_is_in_another_language_says_which(book_row):
    row = book_row(_solr_item(_work_with_readable_edition(["ger"])))

    assert row.cta_note == "Available in German"


@pytest.mark.parametrize("language", [["eng"], ["ger", "eng"], []])
def test_a_work_whose_readable_copy_is_in_the_readers_language_or_an_unknown_one_says_nothing(book_row, language):
    row = book_row(_solr_item(_work_with_readable_edition(language)))

    assert row.cta_note == ""


def test_a_work_that_cannot_be_read_here_says_nothing(book_row):
    doc = _work_with_readable_edition(["ger"])
    doc["editions"]["docs"][0]["availability"] = {"status": "error"}

    assert book_row(_solr_item(doc)).cta_note == ""


def _listed_edition():
    return _Thing(key="/books/OL2M", title="Walden", works=[SimpleNamespace(key="/works/OL1W", get_authors=list)], get_authors=list)


@pytest.mark.parametrize(("language", "note"), [(["eng"], "Available in English"), (["ger"], "Available in German"), ([], "Available in another edition")])
def test_an_unreadable_edition_offers_another_readable_edition_of_the_book_and_says_so(book_row, language, note):
    other = {"key": "/books/OL9M", "title": "Walden", "language": language, "availability": OPEN}

    row = book_row(_edition_item(_listed_edition(), other_edition=other))

    assert (row.title, row.url) == ("Walden", "/books/OL2M/Walden")
    assert row.cta_html == "button for /books/OL9M"
    assert row.cta_note == note


def test_a_readable_edition_keeps_its_own_button(book_row):
    other = {"key": "/books/OL9M", "title": "Walden", "language": ["eng"], "availability": OPEN}

    row = book_row(_edition_item(_listed_edition(), other_edition=other, availability=OPEN))

    assert row.cta_html == "button for /books/OL2M"
    assert row.cta_note == ""


def test_an_unreadable_edition_with_no_readable_alternative_keeps_its_own_button(book_row):
    other = {"key": "/books/OL9M", "title": "Walden", "language": ["eng"], "availability": {"status": "error"}}

    row = book_row(_edition_item(_listed_edition(), other_edition=other))

    assert row.cta_html == "button for /books/OL2M"
    assert row.cta_note == ""


def _author(n, name, **dates):
    document = _Thing(key=f"/authors/OL{n}A", name=name, **dates)
    return SimpleNamespace(key=document.key, type="author", title=name, url=document.key, document=document, notes=None, last_update=0, get_cover=lambda: None)


@pytest.fixture
def author_page(page, monkeypatch):
    monkeypatch.setattr(list_page, "shelf_button_for", lambda *args, **kwargs: "")
    monkeypatch.setattr(list_page, "_author_work_counts", lambda keys: {"/authors/OL1A": 253})
    return page


def _mixed(books=60):
    return [_author(1, "Le Guin"), *(_seed(f"/works/OL{i}W") for i in range(books)), _seed("subject:rivers"), _author(2, "Butler")]


def test_authors_sit_above_the_first_page_and_only_books_are_paged(author_page):
    view = author_page.build(_list(_mixed()), layout="details")

    assert _resolved_keys(author_page) == [f"/works/OL{i}W" for i in range(50)]
    assert [(row.title, row.work_count) for row in view.authors] == [("Le Guin", 253), ("Butler", None)]
    assert [row.title for row in view.subjects] == ["rivers"]
    assert (view.sectioned, view.total_pages) == (True, 2)


def test_later_pages_and_the_readable_filter_leave_authors_out(author_page):
    author_page.summary.update(ACCESS)

    assert author_page.build(_list(_mixed()), page=1, layout="details").authors == []
    assert author_page.build(_list(_mixed()), readable_only=True).authors == []


def test_title_sorts_authors_by_name_within_their_own_section(author_page):
    assert [row.title for row in author_page.build(_list(_mixed()), sort="title").authors] == ["Butler", "Le Guin"]


def test_a_list_of_only_authors_is_paged_and_has_no_sections(author_page):
    authors = [_author(n, f"Author {n}") for n in range(1, 61)]

    view = author_page.build(_list(authors), page=1, layout="details")

    assert [row.title for row in view.authors] == [f"Author {n}" for n in range(51, 61)]
    assert (view.sectioned, view.rows, view.total_pages) == (False, [], 2)


@pytest.mark.parametrize(
    ("dates", "expected"),
    [
        ({"birth_date": "21 October 1929", "death_date": "22 January 2018"}, "1929\u20132018"),
        ({"birth_date": "c. 1939"}, "Born 1939"),
        ({"death_date": "1616"}, "Died 1616"),
        ({"birth_date": "unknown"}, ""),
        ({}, ""),
    ],
)
def test_lifespan_takes_the_years_from_free_text_dates(dates, expected):
    assert list_page._lifespan(_Thing(**dates)) == expected
