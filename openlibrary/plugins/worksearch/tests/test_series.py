"""A book's series: the chip above its title, and the book page's Series section."""

import httpx2
import pytest
import web
from bs4 import BeautifulSoup

from openlibrary.core.jinja import render_jinja_macro, render_jinja_template
from openlibrary.core.lists.model import get_work_sort_key
from openlibrary.plugins.worksearch import series
from openlibrary.plugins.worksearch.series import SeriesBook, SeriesEdge, WorkSeries, series_total


def book(position: str, key: str = "", **kwargs) -> SeriesBook:
    defaults = {"title": f"Book {position}", "cover_id": None, "authors": ("Dav Pilkey",)}
    return SeriesBook(key=key or f"/works/OL{position or 'x'}W", position=position, **{**defaults, **kwargs})


class FakeSolr:
    def __init__(self, docs=None, error=None, num_found=None):
        self.docs = docs or []
        self.num_found = len(self.docs) if num_found is None else num_found
        self.error = error
        self.queries: list[str] = []

    async def select_async(self, query, **kwargs):
        self.queries.append(query)
        if self.error:
            raise self.error
        return web.storage(num_found=self.num_found, docs=[web.storage(doc) for doc in self.docs])


@pytest.fixture
def solr(monkeypatch):
    def install(docs=None, error=None, num_found=None) -> FakeSolr:
        fake = FakeSolr(docs, error, num_found)
        monkeypatch.setattr(series, "get_solr", lambda: fake)
        return fake

    return install


@pytest.fixture
def english(request_context_fixture):
    request_context_fixture(lang="en")


@pytest.mark.parametrize(
    ("position", "total", "label"),
    [
        ("3", 7, "#3 of 7 in Harry Potter"),
        ("3", None, "#3 in Harry Potter"),
        # A series with one book on file is rarely a series of one.
        ("1", 1, "#1 in Harry Potter"),
        # A total the book's own place contradicts is stale, so it is left out.
        ("9", 7, "#9 in Harry Potter"),
        ("1-7", 7, "#1-7 in Harry Potter"),
        ("2.5", 7, "#2.5 in Harry Potter"),
        ("Prequel", 7, "Harry Potter: Prequel"),
        ("", 7, "Harry Potter"),
        (None, None, "Harry Potter"),
    ],
)
def test_the_chip_says_where_a_book_is_in_its_series(english, position, total, label):
    html = render_jinja_macro("SeriesChip.html.jinja", "series_chip", series=SeriesEdge("OL1L", "Harry Potter", position, total))

    chip = BeautifulSoup(html, "lxml").select_one("a.series-chip")
    assert " ".join(chip.get_text().split()) == label
    assert chip["href"] == "/series/OL1L/Harry_Potter"


@pytest.mark.parametrize(
    ("position", "total", "label"),
    [("3", 7, "#3 of 7"), ("3", None, "#3"), ("1-7", 7, "#1-7"), ("Prequel", 7, "Prequel"), ("", 7, None), (None, None, None)],
)
def test_on_the_series_own_page_the_chip_gives_only_the_place(english, position, total, label):
    edge = SeriesEdge("OL1L", "Harry Potter", position, total, show_name=False)
    chip = BeautifulSoup(render_jinja_macro("SeriesChip.html.jinja", "series_chip", series=edge), "lxml").select_one("a.series-chip")

    assert (" ".join(chip.get_text().split()) if chip else None) == label


def test_a_series_has_a_total_when_its_books_run_unbroken_from_one():
    assert series_total(["1", "2", "3"]) == 3
    assert series_total(["1", "2.5", "Prequel", ""]) == 1
    # A collection covers the books it holds.
    assert series_total(["1", "1-9"]) == 9
    assert series_total(["1-3", "4-6", "7"]) == 7
    # Book 5 with no 3 or 4 on file: the series may well run past 5 too.
    assert series_total(["1", "2", "5"]) is None
    assert series_total(["2", "3"]) is None
    assert series_total(["", "Prequel"]) is None


def test_a_huge_position_is_left_out_of_the_total():
    assert series_total(["1", "2", "1-999999999999"]) == 2
    assert series_total(["1", "999999999"]) == 1


@pytest.mark.asyncio
async def test_one_query_fetches_the_positions_in_every_series(solr):
    fake = solr(
        [
            {"key": "/works/OL2W", "series_key": ["OL1L"], "series_position": ["2"]},
            {"key": "/works/OL1W", "series_key": ["OL9L", "OL1L", "OL2L"], "series_position": ["4", "1"]},
        ]
    )

    positions = await series.get_series_positions_async(["OL1L", "OL2L", "OL1L", "not-an-olid"])

    assert fake.queries == ["series_key:(OL1L OR OL2L)"]
    # A doc with fewer positions than series has no position in the later ones.
    assert positions == {"OL1L": ["2", "1"], "OL2L": [""]}


@pytest.mark.asyncio
async def test_one_query_fetches_the_books_of_every_series_in_reading_order(solr):
    fake = solr(
        [
            {"key": "/works/OL2W", "title": "Two", "series_key": ["OL1L"], "series_position": ["2"], "author_name": ["A"], "cover_i": 5},
            {"key": "/works/OL1W", "title": "One", "series_key": ["OL9L", "OL1L", "OL2L"], "series_position": ["4", "1", ""]},
        ]
    )

    books, complete = await series.get_series_books_async(["OL1L", "OL2L"])

    assert complete

    assert fake.queries == ["series_key:(OL1L OR OL2L)"]
    assert [(b.key, b.position) for b in books["OL1L"]] == [("/works/OL1W", "1"), ("/works/OL2W", "2")]
    assert [(b.key, b.position) for b in books["OL2L"]] == [("/works/OL1W", "")]
    assert books["OL1L"][1].cover_url.endswith("/b/id/5-M.jpg")


def test_books_sort_as_the_series_page_sorts_them():
    books = [book("1-7"), book(""), book("10"), book("2.5"), book("2"), book("1-3"), book("Prequel"), book("1")]

    ours = sorted(books, key=series._sort_key)
    theirs = sorted(books, key=lambda b: get_work_sort_key((b, {"position": b.position})))  # type: ignore[arg-type]

    assert [b.position for b in ours] == [b.position for b in theirs]
    assert [b.position for b in ours][:4] == ["1", "2", "2.5", "10"]


@pytest.mark.parametrize(
    ("title", "subtitle", "short"),
    [
        ("Captain Underpants and the Attack of the Talking Toilets", None, "The Attack of the Talking Toilets"),
        ("Captain Underpants & the perilous plot", None, "The perilous plot"),
        ("Captain Underpants: the invasion", None, "The invasion"),
        # A title that is only the series' name gives way to its subtitle.
        ("Captain Underpants", "The First Epic Novel", "The First Epic Novel"),
        ("Captain Underpants", None, "Captain Underpants"),
        # Too little left over to stand alone.
        ("Captain Underpants 2", None, "Captain Underpants 2"),
        ("Captain Underpants (series) 1-4", None, "Captain Underpants (series) 1-4"),
        ("Captain Underpants 1-12", None, "Captain Underpants 1-12"),
        ("Captain Underpants' Big Book", None, "Captain Underpants' Big Book"),
        # The series' name is only the start of a longer word.
        ("Captain Underpantsless Returns", None, "Captain Underpantsless Returns"),
        ("The Adventures of Captain Underpants", None, "The Adventures of Captain Underpants"),
    ],
)
def test_the_short_title_drops_the_series_name(title, subtitle, short):
    assert book("1", title=title, subtitle=subtitle).short_title("Captain Underpants") == short


@pytest.mark.asyncio
async def test_no_series_means_no_query(solr):
    fake = solr()

    assert await series.get_series_positions_async([]) == {}
    assert fake.queries == []


@pytest.mark.asyncio
async def test_a_failed_lookup_leaves_the_series_without_totals(solr):
    solr(error=httpx2.ConnectError("down"))

    assert await series.get_series_positions_async(["OL1L"]) == {}


@pytest.mark.asyncio
async def test_a_series_with_more_books_than_the_query_returns_has_no_total(solr):
    docs = [{"key": f"/works/OL{n}W", "series_key": ["OL1L"], "series_position": [str(n)]} for n in range(1, 101)]

    solr(docs, num_found=100)
    assert await series.get_series_totals_async(docs[:1]) == {"OL1L": 100}

    solr(docs, num_found=101)
    assert await series.get_series_totals_async(docs[:1]) == {}


def test_a_series_with_more_books_than_the_query_returns_still_lists_them_without_a_count(solr, english):
    solr([{"key": f"/works/OL{n}W", "title": f"Book {n}", "series_key": ["OL1L"], "series_position": [str(n)]} for n in (1, 2)], num_found=3)
    work = web.storage(key="/works/OL1W", series=[{"series": web.storage(key="/series/OL1L", name="Crime Classics"), "position": "1"}])

    [crime_classics] = series.get_work_series(work)
    section = BeautifulSoup(render_jinja_template("books/series.html.jinja", work_series=[crime_classics]), "lxml")

    assert crime_classics.edge.total is None
    assert len(section.select(".work-series__book")) == 2
    assert section.select_one(".work-series__count") is None


@pytest.mark.asyncio
async def test_totals_cover_every_series_of_each_doc_on_the_page(solr):
    fake = solr(
        [
            {"key": "/works/OL1W", "series_key": ["OL1L"], "series_position": ["1-6"]},
            {"key": "/works/OL3W", "series_key": ["OL1L"], "series_position": ["7"]},
            {"key": "/works/OL2W", "series_key": ["OL2L"], "series_position": [""]},
        ]
    )
    docs = [
        # /search's processed doc, a raw Solr doc, a doc in two series, and one in none.
        web.storage(series=[web.storage(series=web.storage(key="OL1L", name="A"), position="3")]),
        {"series_key": ["OL2L"], "series_name": ["B"], "series_position": [""]},
        {"series_key": ["OL1L", "OL3L"], "series_position": ["1", "1"]},
        {"key": "/works/OL9W"},
    ]

    totals = await series.get_series_totals_async(docs)

    assert fake.queries == ["series_key:(OL1L OR OL2L OR OL3L)"]
    # OL2L has no numbered book, so it has no total, and Solr has no books for OL3L.
    assert totals == {"OL1L": 7}


def test_a_work_gets_each_of_its_series_with_its_own_place_in_it(solr):
    solr(
        [
            {"key": "/works/OL1W", "series_key": ["OL1L", "OL2L"], "series_position": ["1", "14"]},
            {"key": "/works/OL2W", "series_key": ["OL1L"], "series_position": ["2"]},
        ]
    )
    work = web.storage(
        key="/works/OL1W",
        series=[
            web.storage(series=web.storage(key="/series/OL1L", name="Land of Oz"), position="1"),
            web.storage(series=web.storage(key="/series/OL2L", name=None), position="14"),
            web.storage(series=web.storage(key="/series/OL3L", name="Not indexed yet"), position=None),
        ],
    )

    first, second, third = series.get_work_series(work)

    assert first.edge == SeriesEdge("OL1L", "Land of Oz", "1", 2)
    assert first.has_other_books
    assert first.current_index == 0
    # A series record with no name goes by its ID.
    assert second.edge == SeriesEdge("OL2L", "OL2L", "14", None)
    assert not second.has_other_books
    assert third.edge == SeriesEdge("OL3L", "Not indexed yet", None, None)
    assert third.books == []


def test_a_work_in_no_series_looks_nothing_up(solr):
    fake = solr()

    assert series.get_work_series(web.storage(key="/works/OL1W")) == []
    assert series.get_work_series(None) == []
    assert fake.queries == []


def work_series(*positions: str, work_key: str = "/works/OL1W") -> WorkSeries:
    books = [book(position) for position in positions]
    return WorkSeries(SeriesEdge("OL1L", "Captain Underpants", "1", None), books, work_key)


def test_the_series_section_lists_the_series_books_and_marks_this_one(english):
    html = render_jinja_template("books/series.html.jinja", work_series=[work_series("1", "2", "", work_key="/works/OL2W")])

    section = BeautifulSoup(html, "lxml").select_one("section.work-series")
    assert section.select_one(".work-series__name a")["href"] == "/series/OL1L/Captain_Underpants"
    assert section.select_one(".work-series__count").get_text() == "3 books"
    assert section.select_one("ol-carousel")["start-item"] == "1"
    books = section.select(".work-series__book")
    # A book with no place in the series gets no number.
    assert [b.select_one(".work-series__position").get_text() if b.select_one(".work-series__position") else None for b in books] == ["#1", "#2", None]
    assert [b.get("aria-current") for b in books] == [None, "true", None]
    assert books[0].select_one("a.work-series__book-title")["href"] == "/works/OL1W/Book_1"
    assert books[0].select_one("ol-shelf-button")["work-key"] == "/works/OL1W"


def test_two_series_share_one_section(english):
    html = render_jinja_template("books/series.html.jinja", work_series=[work_series("1", "2"), work_series("1", "2")])

    soup = BeautifulSoup(html, "lxml")
    assert len(soup.select("section.work-series")) == 1
    assert len(soup.select(".work-series__block")) == 2


def test_a_series_with_no_other_book_gets_no_section(english):
    html = render_jinja_template("books/series.html.jinja", work_series=[work_series("1"), work_series()])

    assert BeautifulSoup(html, "lxml").select_one(".work-series") is None
