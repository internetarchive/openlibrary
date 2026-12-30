"""Tests for the template helpers in openlibrary.plugins.upstream.mybooks."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import web

from infogami.infobase.client import LazyObject
from infogami.utils import macro
from openlibrary.core.booknotes import Booknotes
from openlibrary.core.bookshelves import Bookshelves
from openlibrary.plugins.upstream import mybooks
from openlibrary.plugins.upstream.mybooks import PatronBooknotes, ReadingLog, edition_key_of, get_reading_states, list_seed_of, shelf_button_for, work_key_of


class Thing:
    """The bits of an infogami Thing these helpers touch."""

    def __init__(self, key, works=None, title=None):
        self.key = key
        self.works = works
        self.title = title

    def get(self, name, default=None):
        return getattr(self, name, default)


class TestWorkKeyOf:
    def test_a_solr_work_doc_is_its_own_work(self):
        assert work_key_of(web.storage(key="/works/OL1W")) == "/works/OL1W"

    def test_a_plain_dict_works_too(self):
        assert work_key_of({"key": "/works/OL1W"}) == "/works/OL1W"

    def test_an_edition_points_at_its_work(self):
        assert work_key_of(Thing("/books/OL2M", works=[Thing("/works/OL1W")])) == "/works/OL1W"
        assert work_key_of({"key": "/books/OL2M", "works": [{"key": "/works/OL1W"}]}) == "/works/OL1W"

    def test_anything_without_a_work_has_no_key(self):
        assert work_key_of(Thing("/books/OL2M")) is None
        assert work_key_of(Thing("/authors/OL3A")) is None
        assert work_key_of({}) is None

    def test_a_carousel_hands_an_edition_doc_its_work(self):
        assert work_key_of({"key": "/books/OL2M", "work_key": "/works/OL1W"}) == "/works/OL1W"

    def test_an_orphaned_edition_indexed_as_a_work_has_none(self):
        # Solr's "fake work" for an edition with no work: the edition's OLID under /works/.
        assert work_key_of({"key": "/works/OL7M"}) is None
        assert work_key_of(web.storage(key="/works/OL7M")) is None
        assert work_key_of({"key": "/books/OL7M", "work_key": "/works/OL7M"}) is None


class TestListSeedOf:
    def test_an_author_or_an_edition_is_its_own_seed(self):
        assert list_seed_of({"key": "/authors/OL3A"}) == "/authors/OL3A"
        assert list_seed_of({"key": "/books/OL2M"}) == "/books/OL2M"

    def test_an_orphaned_edition_indexed_as_a_work_is_the_edition(self):
        assert list_seed_of({"key": "/works/OL7M"}) == "/books/OL7M"

    def test_nothing_else_is_a_seed(self):
        assert list_seed_of({"key": "/works/OL1W"}) is None
        assert list_seed_of({}) is None


class TestEditionKeyOf:
    def test_an_edition_is_its_own(self):
        assert edition_key_of(Thing("/books/OL2M")) == "/books/OL2M"
        assert edition_key_of({"key": "/books/OL2M", "work_key": "/works/OL1W"}) == "/books/OL2M"

    def test_a_solr_result_selected_an_edition(self):
        assert edition_key_of({"key": "/works/OL1W", "editions": [{"key": "/books/OL2M"}]}) == "/books/OL2M"
        assert edition_key_of({"key": "/works/OL1W", "editions": {"docs": [web.storage(key="/books/OL2M")]}}) == "/books/OL2M"

    def test_a_logged_edition_beats_the_first_edition_key(self):
        assert edition_key_of({"key": "/works/OL1W", "logged_edition": "/books/OL9M", "edition_key": ["OL2M"]}) == "/books/OL9M"
        assert edition_key_of({"key": "/works/OL1W", "edition_key": ["OL2M", "OL3M"]}) == "/books/OL2M"

    def test_none_without_one(self):
        assert edition_key_of({"key": "/works/OL1W"}) is None
        assert edition_key_of({"key": "/works/OL1W", "editions": LazyObject(lambda: [Thing("/books/OL2M")])}) is None
        assert edition_key_of(Thing("/works/OL1W")) is None


FINISHED = {"shelf": 3, "rating": 4, "read_date": "2026-08", "event_id": 7}


class TestShelfButtonFor:
    def render(self, doc, **kwargs):
        with (
            patch("openlibrary.plugins.upstream.mybooks.accounts.get_current_user", return_value=web.storage(key="/people/tester")),
            patch("openlibrary.plugins.upstream.mybooks.get_reading_state_sync", return_value={1: FINISHED}) as get_state,
        ):
            html = shelf_button_for(doc, **kwargs)
        return html, get_state

    def test_nothing_for_a_doc_that_is_neither_book_nor_author(self):
        html, get_state = self.render(Thing("/subjects/fantasy"))
        assert html == ""
        assert shelf_button_for({}) == ""
        get_state.assert_not_called()

    def test_a_row_gets_the_reader_and_their_state(self):
        html, _ = self.render(web.storage(key="/works/OL1W", title="Dune", edition_key=["OL2M"]))
        assert 'variant="split"' in html
        assert 'work-key="/works/OL1W"' in html
        assert 'book-title="Dune"' in html
        assert 'edition-key="OL2M"' in html
        assert 'user-key="/people/tester"' in html
        assert "data-hydrated" in html
        assert 'shelf="3"' in html
        assert 'rating="4"' in html
        assert 'read-date="2026-08" event-id="7"' in html

    def test_a_page_that_has_the_reader_and_their_states_looks_neither_up(self):
        with patch("openlibrary.plugins.upstream.mybooks.accounts.get_current_user", side_effect=AssertionError("looked the reader up")):
            html = shelf_button_for(
                web.storage(key="/works/OL1W", title="Dune"), reading_states={"/works/OL1W": {}}, user=web.storage(key="/people/reader"), user_known=True
            )
        assert 'user-key="/people/reader"' in html

    def test_a_passed_reader_is_kept_when_the_button_looks_up_their_states(self):
        html, get_state = self.render(web.storage(key="/works/OL1W", title="Dune"), user=web.storage(key="/people/reader"), user_known=True)
        assert 'user-key="/people/reader"' in html
        get_state.assert_called_once()

    def test_a_passed_reader_is_not_looked_up_again(self):
        with patch("openlibrary.plugins.upstream.mybooks.accounts.get_current_user", side_effect=AssertionError("looked the reader up")):
            html = shelf_button_for(web.storage(key="/works/OL1W", title="Dune"), reading_states={"/works/OL1W": {}}, user=web.storage(key="/people/reader"))
        assert 'user-key="/people/reader"' in html

    def test_a_visitor_looks_nothing_up(self):
        with patch("openlibrary.plugins.upstream.mybooks.accounts.get_current_user", side_effect=AssertionError("looked the reader up")):
            html = shelf_button_for(web.storage(key="/works/OL1W", title="Dune"), user=None, user_known=True)
        assert "user-key" not in html

    def test_an_orphaned_edition_from_search_can_only_join_a_list(self):
        html, get_state = self.render(web.storage(key="/works/OL7M", title="An orphan", edition_key=["OL7M"]))
        assert 'work-key="/books/OL7M"' in html
        assert "lists-only" in html
        assert "edition-key" not in html
        get_state.assert_not_called()

        _, get_state = self.render(web.storage(key="/works/OL7M"), async_load=True)
        get_state.assert_not_called()

    def test_the_page_state_is_used_when_given(self):
        html, get_state = self.render(web.storage(key="/works/OL1W", title="Dune"), reading_states={"/works/OL1W": {"shelf": 1}})
        assert 'shelf="1"' in html
        get_state.assert_not_called()

    def test_an_edition_shelves_its_work_under_the_work_title(self):
        html, _ = self.render(Thing("/books/OL2M", works=[Thing("/works/OL1W", title="Dune")], title="Dune (1st ed.)"))
        assert 'work-key="/works/OL1W"' in html
        assert 'edition-key="OL2M"' in html
        assert 'book-title="Dune"' in html

    def test_an_async_load_card_carries_no_reader(self):
        html, get_state = self.render({"key": "/books/OL2M", "work_key": "/works/OL1W", "title": "Dune"}, variant="icon", async_load=True)
        assert 'variant="icon"' in html
        assert 'edition-key="OL2M"' in html
        assert "user-key" not in html
        assert "data-hydrated" not in html
        assert "shelf=" not in html
        get_state.assert_not_called()

    def test_the_title_is_escaped(self):
        html, _ = self.render(web.storage(key="/works/OL1W", title='Say "hi" <b>'))
        assert 'book-title="Say &#34;hi&#34; &lt;b&gt;"' in html

    def test_an_author_gets_the_lists_only_control_under_their_name(self):
        # An author's `title` is an honorific, not a name.
        html, get_state = self.render(web.storage(key="/authors/OL3A", name="Ursula K. Le Guin", title="OBE"))
        assert "lists-only" in html
        assert 'work-key="/authors/OL3A"' in html
        assert 'book-title="Ursula K. Le Guin"' in html
        assert 'user-key="/people/tester"' in html
        assert "edition-key" not in html
        assert "shelf=" not in html
        get_state.assert_not_called()

    def test_an_orphaned_edition_can_only_join_a_list(self):
        html, _ = self.render(Thing("/books/OL2M", title="Orphan"))
        assert "lists-only" in html
        assert 'work-key="/books/OL2M"' in html
        assert "edition-key" not in html


class TestGetReadingStates:
    def test_signed_out_is_empty_without_querying(self):
        with patch("openlibrary.plugins.upstream.mybooks.get_reading_state_sync") as get_state:
            assert get_reading_states(None, [{"key": "/works/OL1W"}]) == {}
        get_state.assert_not_called()

    def test_keys_the_result_by_work_key(self):
        docs = [
            web.storage(key="/works/OL1W"),
            Thing("/books/OL5M", works=[Thing("/works/OL2W")]),
            Thing("/authors/OL3A"),
            web.storage(key="/works/OL1W"),  # the same work twice on a page
        ]
        states = {
            1: {"shelf": 1, "rating": None, "read_date": None, "event_id": None},
            2: {"shelf": None, "rating": 3, "read_date": None, "event_id": None},
        }
        with patch("openlibrary.plugins.upstream.mybooks.get_reading_state_sync", return_value=states) as get_state:
            result = get_reading_states(web.storage(key="/people/tester"), docs)

        assert result == {"/works/OL1W": states[1], "/works/OL2W": states[2]}
        username, work_ids = get_state.call_args.args
        assert username == "tester"
        assert sorted(work_ids) == [1, 2]


def _make_user(mock_site):
    mock_site.save({"key": "/people/testuser", "type": {"key": "/type/user"}})
    return mock_site.get("/people/testuser")


def _make_notes_data(*entries):
    """Build the raw list-of-dicts format that Booknotes.get_notes_grouped_by_work returns."""
    return [{"work_id": wid, "notes": notes} for wid, notes in entries]


def _make_patron_booknotes(mock_site):
    return PatronBooknotes(_make_user(mock_site))


def _save_fixtures(mock_site):
    mock_site.save({"key": "/works/OL1W", "type": {"key": "/type/work"}, "title": "Test Work"})
    mock_site.save({"key": "/books/OL123M", "type": {"key": "/type/edition"}, "title": "Edition 123"})
    mock_site.save({"key": "/books/OL456M", "type": {"key": "/type/edition"}, "title": "Edition 456"})


class TestGetNotes:
    def test_notes_grouped_into_dict_by_edition(self, mock_site):
        """Notes list-of-dicts is transformed into a dict keyed by edition_id."""
        _save_fixtures(mock_site)
        notes = _make_notes_data(
            (
                1,
                [
                    {"edition_id": 123, "notes": "note A"},
                    {"edition_id": 456, "notes": "note B"},
                ],
            ),
        )
        with patch.object(Booknotes, "get_notes_grouped_by_work_sync", return_value=notes):
            result = _make_patron_booknotes(mock_site).get_notes()

        entry = result[0]
        assert entry["notes"] == {123: "note A", 456: "note B"}
        assert entry.work_id == 1
        assert entry.work_key == "/works/OL1W"

    def test_work_and_editions_attached(self, mock_site):
        """Each entry carries the matching work and edition objects from the store."""
        _save_fixtures(mock_site)
        notes = _make_notes_data(
            (
                1,
                [
                    {"edition_id": 123, "notes": "note A"},
                    {"edition_id": 456, "notes": "note B"},
                ],
            ),
        )
        with patch.object(Booknotes, "get_notes_grouped_by_work_sync", return_value=notes):
            result = _make_patron_booknotes(mock_site).get_notes()

        entry = result[0]
        assert entry["work_key"] == "/works/OL1W"
        assert entry["work"].key == "/works/OL1W"
        assert entry["work"].title == "Test Work"
        assert 123 in entry["editions"]
        assert 456 in entry["editions"]
        assert entry["editions"][123].key == "/books/OL123M"

    def test_work_level_note_excluded_from_editions(self, mock_site):
        """A note with NULL_EDITION_VALUE appears in notes but not in editions dict."""
        _save_fixtures(mock_site)
        notes = _make_notes_data(
            (
                1,
                [
                    {"edition_id": 123, "notes": "edition note"},
                    {"edition_id": Booknotes.NULL_EDITION_VALUE, "notes": "work-level note"},
                ],
            ),
        )
        with patch.object(Booknotes, "get_notes_grouped_by_work_sync", return_value=notes):
            result = _make_patron_booknotes(mock_site).get_notes()

        entry = result[0]
        assert Booknotes.NULL_EDITION_VALUE in entry["notes"]
        assert entry["notes"][Booknotes.NULL_EDITION_VALUE] == "work-level note"
        assert Booknotes.NULL_EDITION_VALUE not in entry["editions"]

    def test_work_level_note_does_not_require_an_edition(self, mock_site):
        """Work-level notes can render without an edition entry."""
        _save_fixtures(mock_site)
        notes = _make_notes_data((1, [{"edition_id": Booknotes.NULL_EDITION_VALUE, "notes": "work-level note"}]))
        with patch.object(Booknotes, "get_notes_grouped_by_work_sync", return_value=notes):
            result = _make_patron_booknotes(mock_site).get_notes()

        entry = result[0]
        assert entry.notes[Booknotes.NULL_EDITION_VALUE] == "work-level note"
        assert Booknotes.NULL_EDITION_VALUE not in entry.editions

    def test_work_level_note_page_renders(self, mock_site, render_template, request_context_fixture):
        """The Notes page renders a work-level note without looking up an edition."""
        request_context_fixture(lang="en")
        macro.load_macros("openlibrary", lazy=True)
        _save_fixtures(mock_site)
        notes = _make_notes_data((1, [{"edition_id": Booknotes.NULL_EDITION_VALUE, "notes": "work-level note"}]))
        with patch.object(Booknotes, "get_notes_grouped_by_work_sync", return_value=notes):
            entries = _make_patron_booknotes(mock_site).get_notes()

        html = render_template("account/notes", entries, _make_user(mock_site), 1)

        assert "My notes for this work" in html
        assert "work-level note" in html

    def test_edition_note_page_links_the_edition_in_one_sentence(self, mock_site, render_template, request_context_fixture):
        """'My notes for an edition of %(title)s' renders the edition link inside the sentence, escaped."""
        request_context_fixture(lang="en")
        macro.load_macros("openlibrary", lazy=True)
        _save_fixtures(mock_site)
        mock_site.save({"key": "/books/OL789M", "type": {"key": "/type/edition"}, "title": "Fish & <Chips>"})
        notes = _make_notes_data((1, [{"edition_id": 123, "notes": "n1"}, {"edition_id": 789, "notes": "n2"}]))
        with patch.object(Booknotes, "get_notes_grouped_by_work_sync", return_value=notes):
            entries = _make_patron_booknotes(mock_site).get_notes()

        html = render_template("account/notes", entries, _make_user(mock_site), 1)

        assert 'My notes for an edition of <a href="/books/OL123M/Edition_123">Edition 123</a>' in html
        assert "Fish &amp; &lt;Chips&gt;</a>" in html
        assert "<Chips>" not in html

    def test_edition_not_in_store_is_none(self, mock_site):
        """An edition referenced in notes but absent from the store is represented as None."""
        mock_site.save({"key": "/works/OL1W", "type": {"key": "/type/work"}, "title": "W"})
        notes = _make_notes_data(
            (
                1,
                [
                    {"edition_id": 999, "notes": "orphan note"},
                ],
            ),
        )
        with patch.object(Booknotes, "get_notes_grouped_by_work_sync", return_value=notes):
            result = _make_patron_booknotes(mock_site).get_notes()

        entry = result[0]
        assert entry["notes"] == {999: "orphan note"}
        assert entry["editions"] == {999: None}

    def test_empty_notes_does_not_lookup_works_or_editions(self, mock_site, monkeypatch):
        get_many_calls = []
        original_get_many = mock_site.get_many

        def tracking_get_many(keys):
            get_many_calls.append(keys)
            return original_get_many(keys)

        monkeypatch.setattr(mock_site, "get_many", tracking_get_many)
        with patch.object(Booknotes, "get_notes_grouped_by_work_sync", return_value=[]):
            result = _make_patron_booknotes(mock_site).get_notes()

        assert result == []
        assert get_many_calls == []

    def test_multiple_works(self, mock_site):
        """Each work gets its own entry with the correct work and edition objects."""
        mock_site.save({"key": "/works/OL1W", "type": {"key": "/type/work"}, "title": "Work One"})
        mock_site.save({"key": "/works/OL2W", "type": {"key": "/type/work"}, "title": "Work Two"})
        mock_site.save({"key": "/books/OL10M", "type": {"key": "/type/edition"}, "title": "Ed 10"})
        mock_site.save({"key": "/books/OL20M", "type": {"key": "/type/edition"}, "title": "Ed 20"})
        notes = _make_notes_data(
            (1, [{"edition_id": 10, "notes": "note on work 1"}]),
            (2, [{"edition_id": 20, "notes": "note on work 2"}]),
        )
        with patch.object(Booknotes, "get_notes_grouped_by_work_sync", return_value=notes):
            result = _make_patron_booknotes(mock_site).get_notes()

        assert len(result) == 2
        assert result[0]["work_key"] == "/works/OL1W"
        assert result[0]["work"].title == "Work One"
        assert result[0]["notes"] == {10: "note on work 1"}
        assert result[1]["work_key"] == "/works/OL2W"
        assert result[1]["work"].title == "Work Two"
        assert result[1]["notes"] == {20: "note on work 2"}

    def test_empty_notes(self, mock_site):
        """When the patron has no notes, an empty list is returned."""
        with patch.object(Booknotes, "get_notes_grouped_by_work_sync", return_value=[]):
            result = _make_patron_booknotes(mock_site).get_notes()
        assert result == []


def test_patron_booknotes_counts_use_sync_booknotes_bridge():
    with (
        patch.object(Booknotes, "count_works_with_notes_by_user_sync", return_value=2) as notes_count,
        patch("openlibrary.plugins.upstream.mybooks.Observations.count_distinct_observations", return_value=3),
    ):
        assert PatronBooknotes.get_counts("alice") == {"notes": 2, "observations": 3}
        notes_count.assert_called_once_with("alice")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sort_order", "expected"),
    [
        ("desc", "created desc"),
        ("asc", "created asc"),
        ("title", "title"),
        ("old", "old"),
        ("rating", "rating"),
        ("want_to_read", "want_to_read"),
        ("not-a-sort", "created desc"),
    ],
)
async def test_reading_log_passes_sort_to_shelf_query(sort_order, expected):
    with patch.object(Bookshelves, "get_users_logged_books", new_callable=AsyncMock) as get_users_logged_books:
        await ReadingLog(user=MagicMock()).get_works_async("want-to-read", sort_order=sort_order)

    assert get_users_logged_books.await_args.kwargs["sort"] == expected


def _render_reading_log(
    monkeypatch, requested: str, owners_page: bool, shelf_count: int = 0, used: str | None = "created desc", year: int | None = None, **params
) -> MagicMock:
    """Renders a shelf where `requested` is the sort asked for and `used` the one the shelf came back in."""
    monkeypatch.setattr(web, "input", lambda **defaults: web.storage(defaults | params, sort=requested))
    monkeypatch.setattr(mybooks, "add_shelf_availability", lambda docs: docs)
    monkeypatch.setattr(mybooks, "get_internet_archive_id", lambda key: "")
    monkeypatch.setattr(mybooks, "render", MagicMock())
    mb = MagicMock(key="want-to-read", is_my_page=owners_page, counts={"want-to-read": shelf_count})
    mb.readlog.get_works.return_value = MagicMock(docs=[], total_results=0, ratings=[], sort=used)

    mybooks.mybooks_readinglog().render_template(mb, year=year)
    return mb


@pytest.mark.parametrize(
    ("requested", "owners_page", "used", "asked_for", "shown"),
    [
        ("rating", True, "rating", "rating", "rating"),
        ("rating", False, "created desc", "desc", "desc"),
        ("title", False, "title", "title", "title"),
        ("title", True, "created desc", "title", "desc"),
        ("title", True, None, "title", None),
    ],
)
def test_reading_log_menu_shows_the_sort_actually_used(monkeypatch, requested, owners_page, used, asked_for, shown):
    mb = _render_reading_log(monkeypatch, requested, owners_page, used=used)

    assert mb.readlog.get_works.call_args.kwargs["sort_order"] == asked_for
    assert mybooks.render["account/reading_log"].call_args.kwargs["sort_order"] == shown


@pytest.mark.parametrize(
    ("requested", "owners_page", "shelf_count", "asked_for", "unavailable"),
    [
        ("title", True, 10, "title", []),
        ("rating", False, 10, "desc", ["rating"]),
        ("title", True, Bookshelves.MAX_SOLR_ORDERED_SHELF_SIZE + 1, "desc", ["title", "old", "want_to_read"]),
        ("rating", True, Bookshelves.MAX_SOLR_ORDERED_SHELF_SIZE + 1, "rating", ["title", "old", "want_to_read"]),
    ],
)
def test_reading_log_menu_leaves_out_unavailable_sorts(monkeypatch, requested, owners_page, shelf_count, asked_for, unavailable):
    mb = _render_reading_log(monkeypatch, requested, owners_page, shelf_count=shelf_count)

    assert mb.readlog.get_works.call_args.kwargs["sort_order"] == asked_for
    assert mybooks.render["account/reading_log"].call_args.kwargs["unavailable_sorts"] == unavailable


@pytest.mark.parametrize(("requested", "used", "shown"), [("asc", "created asc", "asc"), ("desc", "created desc", "desc"), ("title", "created desc", "desc")])
def test_year_page_only_sorts_by_date_added(monkeypatch, requested, used, shown):
    monkeypatch.setattr(mybooks, "get_fulltext_min", lambda: "borrowable")
    mb = _render_reading_log(monkeypatch, requested, owners_page=True, used=used, year=2026, q="tolkien", mode="ebooks")

    asked_for = mb.readlog.get_works.call_args.kwargs
    assert asked_for["sort_order"] == shown
    assert asked_for["year"] == 2026
    assert asked_for["q"] == "tolkien"
    assert asked_for["fq"]
    rendered = mybooks.render["account/reading_log"].call_args.kwargs
    assert rendered["sort_order"] == shown
    assert set(rendered["unavailable_sorts"]) == {"title", "old", "rating", "want_to_read"}


@pytest.mark.parametrize(
    ("selected_year", "value", "label"),
    [(None, "all", "All Time"), ("2026", "2026", "2026 (3)"), ("1999", "1999", "1999")],
)
def test_year_menu(selected_year, value, label):
    mb = mybooks.MyBooksTemplate.__new__(mybooks.MyBooksTemplate)
    mb.username = "alice"
    mb.yearly_reads = [(2026, 3), (2024, 1)]
    mb.selected_year = selected_year

    menu = mb.get_year_menu()

    assert (menu.selected_value, menu.selected_label) == (value, label)
    assert [(item.label, item.url) for item in menu.items] == [
        ("All Time", "/people/alice/books/already-read"),
        ("2026 (3)", "/people/alice/books/already-read/year/2026"),
        ("2024 (1)", "/people/alice/books/already-read/year/2024"),
    ]


class TestPendingActionBanner:
    def test_the_continue_link_is_tracked(self, request_context_fixture):
        request_context_fixture(lang="en")
        cookie = '{"action": "Want to Read", "name": "Dune", "url": "/works/OL1W"}'
        # __new__ skips __init__, which loads the member from infobase; the banner doesn't need it.
        html = object.__new__(mybooks.MyBooksTemplate).get_pending_action_banner(cookie)

        assert '<a href="/works/OL1W" class="pending-action-link"' in html
        assert 'data-ol-link-track="PreserveIntent|Continue"' in html


class TestMyBooksTemplateUnknownUser:
    def test_username_is_escaped_in_the_404_body(self, mock_site, monkeypatch):
        monkeypatch.setattr(web.ctx, "headers", [], raising=False)
        with pytest.raises(web.HTTPError) as exc_info:
            mybooks.MyBooksTemplate('<img src=x onerror="alert(1)">', "books")
        assert exc_info.value.data == "User &lt;img src=x onerror=&quot;alert(1)&quot;&gt;"


class TestReadinglogYearly:
    class Redirect(Exception):
        pass

    @pytest.fixture
    def page(self, monkeypatch):
        def make(is_my_page, is_public):
            mb = MagicMock(is_my_page=is_my_page, is_public=is_public, yearly_reads=None)
            mb.user.key = "/people/someone"
            mb.render.return_value = "rendered"
            monkeypatch.setattr(mybooks, "MyBooksTemplate", lambda username, key: mb)
            monkeypatch.setattr(mybooks.mybooks_readinglog, "render_template", lambda self, mb, **kw: "template")

            def seeother(url):
                return self.Redirect(url)

            monkeypatch.setattr(mybooks.web, "seeother", seeother)
            return mb

        return make

    def test_a_visitor_to_a_private_log_is_sent_to_the_profile(self, page):
        mb = page(is_my_page=False, is_public=False)
        with pytest.raises(self.Redirect, match="/people/someone"):
            mybooks.readinglog_yearly().GET("someone", "2024")
        mb.render.assert_not_called()

    def test_a_visitor_to_a_public_log_sees_the_page(self, page):
        page(is_my_page=False, is_public=True)
        assert mybooks.readinglog_yearly().GET("someone", "2024") == "rendered"

    def test_the_owner_of_a_private_log_sees_the_page(self, page):
        page(is_my_page=True, is_public=False)
        assert mybooks.readinglog_yearly().GET("someone", "2024") == "rendered"


class TestAvailabilityComesFromSolr:
    """My Books pages never wait on archive.org for availability; load-availability.js checks in the browser."""

    @pytest.fixture(autouse=True)
    def no_archive_org(self, monkeypatch):
        for name in ("get_availability", "get_availability_async"):
            monkeypatch.setattr(f"openlibrary.core.lending.{name}", MagicMock(side_effect=AssertionError("asked archive.org")))
        monkeypatch.setattr(mybooks, "render", MagicMock())
        monkeypatch.setattr("openlibrary.plugins.worksearch.code.get_solr_scan_access", lambda ocaids: {"openscan": "public", "lentscan": "borrowable"})

    def test_a_work_public_through_another_edition_offers_its_scan_as_what_it_is(self):
        """The Bell Jar: public through an edition with no scan, but its scans can only be borrowed."""
        work = web.storage(key="/works/OL1W", ia=["lentscan"], ebook_access="public")

        mybooks.add_shelf_availability([work])

        assert work.availability["status"] == "borrow_available"
        assert work.availability["from_ebook_access"]

    def test_a_shelf_offers_the_works_best_scan(self, monkeypatch):
        monkeypatch.setattr(web, "input", lambda **defaults: web.storage(defaults))
        monkeypatch.setattr(mybooks, "get_internet_archive_id", lambda key: "")
        shelved = web.storage(key="/books/OL2M", ia=["printdisabledscan"], ebook_access="printdisabled")
        work = web.storage(key="/works/OL1W", title="Lent", ia=["bestscan", "printdisabledscan"], ebook_access="borrowable", editions=[shelved])
        mb = MagicMock(key="want-to-read", is_my_page=False, counts={"want-to-read": 1})
        mb.readlog.get_works.return_value = MagicMock(docs=[work], total_results=1, ratings=[], sort="created desc")

        mybooks.mybooks_readinglog().render_template(mb)

        assert work.availability["identifier"] == "bestscan"
        assert work.availability["status"] == "borrow_available"
        assert work.availability["from_ebook_access"]
        assert work.availability["openlibrary_work"] == "OL1W"
        assert "availability" not in shelved

    def test_the_overview_carousels_take_availability_from_ebook_access(self):
        edition = web.storage(key="/books/OL1M", ia=["editionscan"], ebook_access="borrowable")
        with_edition = web.storage(key="/works/OL1W", title="Lent", editions=[edition])
        without = web.storage(key="/works/OL2W", title="Open", ia=["openscan"], ebook_access="public")
        mb = MagicMock(me=None, is_public=True)
        mb.readlog.get_works.side_effect = lambda shelf, limit: MagicMock(docs=[with_edition, without] if shelf == "want-to-read" else [])

        mybooks.mybooks_home().render_template(mb)

        assert edition.availability["identifier"] == "editionscan"
        assert without.availability["status"] == "open"


def test_my_books_renders_without_loans_when_archive_org_fails(monkeypatch):
    monkeypatch.setattr(mybooks, "get_loans_of_user", MagicMock(side_effect=TimeoutError("archive.org")))
    monkeypatch.setattr(mybooks, "render", MagicMock())
    mb = MagicMock(is_my_page=False)
    mb.readlog.get_works.return_value = MagicMock(docs=[])

    mybooks.mybooks_home().render_template(mb)

    (_, docs), _ = mybooks.render["account/mybooks"].call_args
    assert docs["loans"].docs == []
