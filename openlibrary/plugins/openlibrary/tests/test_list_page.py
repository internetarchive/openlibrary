from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from openlibrary.plugins.openlibrary import list_page
from openlibrary.plugins.openlibrary.list_page import ALREADY_READ, WANT_TO_READ, Progress, build_list_page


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

    view = page.build(_list(seeds), page=1)

    assert _resolved_keys(page) == [seed.key for seed in seeds[50:100]]
    assert (view.page, view.total_pages) == (2, 3)


def test_covers_show_a_hundred_to_a_page(page):
    seeds = [_seed(f"/works/OL{i}W") for i in range(120)]

    view = page.build(_list(seeds), layout="grid")

    assert len(_resolved_keys(page)) == 100
    assert view.layout == "grid"
    assert view.total_pages == 2


def test_a_page_past_the_end_shows_the_last_page(page):
    seeds = [_seed(f"/works/OL{i}W") for i in range(60)]

    view = page.build(_list(seeds), page=9)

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

    page.build(_list(seeds), sort=sort, page=1)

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

    assert len(_resolved_keys(page)) == 6
    assert (view.readable_only, view.readable_count) == (False, 3)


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


def test_more_lists_leaves_out_this_one(page):
    def other(n):
        return SimpleNamespace(key=f"/people/reader/lists/OL{n}L", name=f"List {n}", seeds=[1] * n, url=lambda: f"/people/reader/lists/OL{n}L")

    owner = SimpleNamespace(key="/people/reader", displayname="Reader", get_lists=lambda: [other(n) for n in range(1, 9)])

    view = page.build(_list([_seed("/works/OL1W")], owner=owner))

    assert [(o.name, o.count) for o in view.more_lists] == [(f"List {n}", n) for n in range(2, 7)]
