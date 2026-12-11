"""A book's series: the chip above its title, and the book page's Series section."""

import httpx
import pytest
import web
from bs4 import BeautifulSoup

from openlibrary.core.jinja import render_jinja_macro, render_jinja_template
from openlibrary.core.lists.model import get_work_sort_key
from openlibrary.plugins.worksearch import series
from openlibrary.plugins.worksearch.series import SeriesBook, SeriesEdge, WorkSeries, series_summary, series_total


def book(position: str, key: str = "", **kwargs) -> SeriesBook:
    defaults = {"title": f"Book {position}", "cover_id": None, "authors": ("Dav Pilkey",), "first_publish_year": 1997}
    return SeriesBook(key=key or f"/works/OL{position or 'x'}W", position=position, **{**defaults, **kwargs})


class FakeSolr:
    def __init__(self, docs=None, error=None):
        self.docs = docs or []
        self.error = error
        self.queries: list[str] = []

    async def select_async(self, query, **kwargs):
        self.queries.append(query)
        if self.error:
            raise self.error
        return web.storage(docs=[web.storage(doc) for doc in self.docs])


@pytest.fixture
def solr(monkeypatch):
    def install(docs=None, error=None) -> FakeSolr:
        fake = FakeSolr(docs, error)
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


def test_a_series_has_a_total_when_its_books_run_unbroken_from_one():
    assert series_total([book("1"), book("2"), book("3")]) == 3
    assert series_total([book("1"), book("2.5"), book("Prequel"), book("")]) == 1
    # A collection covers the books it holds.
    assert series_total([book("1"), book("1-9")]) == 9
    assert series_total([book("1-3"), book("4-6"), book("7")]) == 7
    # Book 5 with no 3 or 4 on file: the series may well run past 5 too.
    assert series_total([book("1"), book("2"), book("5")]) is None
    assert series_total([book("2"), book("3")]) is None
    assert series_total([book(""), book("Prequel")]) is None


@pytest.mark.parametrize(
    ("books", "summary"),
    [
        ([book("1"), book("2")], "A series of 2 books by Dav Pilkey, first published in 1997."),
        ([book("1", first_publish_year=None), book("2", first_publish_year=None)], "A series of 2 books by Dav Pilkey."),
        ([book("1", authors=()), book("2", authors=())], "A series of 2 books, first published in 1997."),
        ([book("1", authors=(), first_publish_year=None)], "A series of 1 book."),
        ([book(""), book("", key="/works/OL2W")], "A series of 2 books by Dav Pilkey, first published in 1997."),
        (
            [book("1"), book("2"), book("1-2"), book("0.5")],
            "A series of 2 books by Dav Pilkey, first published in 1997. Plus 2 collection or companion books.",
        ),
        # Someone credited on one book in four did not write the series.
        (
            [book("1"), book("2"), book("3"), book("4", authors=("Dav Pilkey", "A Translator"))],
            "A series of 4 books by Dav Pilkey, first published in 1997.",
        ),
        ([], ""),
    ],
)
def test_the_summary_says_how_many_books_by_whom_and_since_when(english, books, summary):
    assert series_summary(books) == summary


def test_books_sort_as_the_series_page_sorts_them():
    books = [book("1-7"), book(""), book("10"), book("2.5"), book("2"), book("1-3"), book("Prequel"), book("1")]

    ours = sorted(books, key=series._sort_key)
    theirs = sorted(books, key=lambda b: get_work_sort_key((b, {"position": b.position})))  # type: ignore[arg-type]

    assert [b.position for b in ours] == [b.position for b in theirs]
    assert [b.position for b in ours][:4] == ["1", "2", "2.5", "10"]


@pytest.mark.asyncio
async def test_one_query_fetches_the_books_of_every_series(solr):
    fake = solr(
        [
            {"key": "/works/OL2W", "title": "Two", "series_key": ["OL1L"], "series_position": ["2"], "author_name": ["A"], "cover_i": 5},
            {"key": "/works/OL1W", "title": "One", "series_key": ["OL9L", "OL1L", "OL2L"], "series_position": ["4", "1", ""], "first_publish_year": 1990},
        ]
    )

    books = await series.get_series_books_async(["OL1L", "OL2L", "OL1L", "not-an-olid"])

    assert fake.queries == ["series_key:(OL1L OR OL2L)"]
    assert [(b.key, b.position) for b in books["OL1L"]] == [("/works/OL1W", "1"), ("/works/OL2W", "2")]
    assert [(b.key, b.position) for b in books["OL2L"]] == [("/works/OL1W", "")]
    # OL9L was not asked for, though a book fetched for another series is in it.
    assert "OL9L" not in books
    assert books["OL1L"][1].cover_url.endswith("/b/id/5-M.jpg")


@pytest.mark.asyncio
async def test_no_series_means_no_query(solr):
    fake = solr()

    assert await series.get_series_books_async([]) == {}
    assert fake.queries == []


@pytest.mark.asyncio
async def test_a_failed_lookup_leaves_the_series_without_books(solr):
    solr(error=httpx.ConnectError("down"))

    assert await series.get_series_books_async(["OL1L"]) == {}


@pytest.mark.asyncio
async def test_totals_cover_the_first_series_of_each_doc_on_the_page(solr):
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

    assert fake.queries == ["series_key:(OL1L OR OL2L)"]
    # OL2L has no numbered book, so it has no total.
    assert totals == {"OL1L": 7}


def work_series(*positions: str, work_key: str = "/works/OL1W") -> WorkSeries:
    books = [book(position) for position in positions]
    return WorkSeries(edge=SeriesEdge("OL1L", "Captain Underpants", "1", series_total(books)), books=books, work_key=work_key)


def test_the_series_section_lists_the_series_books_and_marks_this_one(english):
    html = render_jinja_template("books/series.html.jinja", work_series=[work_series("1", "2", "3", work_key="/works/OL2W")])

    section = BeautifulSoup(html, "lxml").select_one("section.work-series")
    assert section.select_one(".work-series__name a")["href"] == "/series/OL1L/Captain_Underpants"
    assert section.select_one(".work-series__summary").get_text() == "A series of 3 books by Dav Pilkey, first published in 1997."
    assert section.select_one("ol-carousel")["start-item"] == "1"
    books = section.select(".work-series__book")
    assert [b.select_one(".work-series__position").get_text() for b in books] == ["Book 1", "Book 2", "Book 3"]
    assert [b.get("aria-current") for b in books] == [None, "true", None]
    # The book being looked at doesn't link to itself.
    assert [b.select_one("a.work-series__title") is not None for b in books] == [True, False, True]
    assert books[0].select_one("a.work-series__title")["href"] == "/works/OL1W/Book_1"


def test_a_series_with_no_other_book_gets_no_section(english):
    html = render_jinja_template("books/series.html.jinja", work_series=[work_series("1"), work_series()])

    assert BeautifulSoup(html, "lxml").select_one(".work-series") is None


def test_a_work_gets_each_of_its_series_with_its_own_place_in_it(solr):
    solr(
        [
            {"key": "/works/OL1W", "title": "One", "series_key": ["OL1L", "OL2L"], "series_position": ["1", "14"]},
            {"key": "/works/OL2W", "title": "Two", "series_key": ["OL1L"], "series_position": ["2"]},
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
