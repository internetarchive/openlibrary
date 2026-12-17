"""The search result row, rendered through its Templetor wrapper and Jinja template."""

import pytest
import web
from bs4 import BeautifulSoup
from markupsafe import Markup

from infogami.utils import macro
from openlibrary.core.jinja import get_jinja_env
from openlibrary.plugins.worksearch.results import build_search_result_row


@pytest.fixture
def render_row(request_context_fixture, monkeypatch):
    request_context_fixture(lang="en")
    macro.load_macros("openlibrary", lazy=True)
    web.ctx.env = web.storage(REQUEST_METHOD="GET", QUERY_STRING="")
    web.ctx.path = web.ctx.fullpath = "/"
    web.ctx.query = ""
    web.ctx.headers = []
    web.template.Template.globals["request"] = web.ctx
    # The user does not matter for the rows under test, and the real lookup needs a request-scoped site.
    monkeypatch.setitem(web.template.Template.globals, "get_current_user", lambda: None)

    def render(doc, **kwargs) -> str:
        kwargs.setdefault("cta", False)
        return str(web.template.Template.globals["macros"]["SearchResultsWork"](doc, **kwargs))

    return render


def test_a_solr_work_row(render_row):
    doc = web.storage(
        key="/works/OL1W",
        title="A Work",
        author_name=["Jane Doe"],
        author_key=["OL1A"],
        editions={"docs": [{"key": "/books/OL1M", "title": "A Work"}]},
        availability={},
    )

    html = render_row(doc)

    assert "A Work" in html
    assert "Jane Doe" in html


def test_highlighting_and_librarian_extras(render_row):
    doc = web.storage(
        key="/books/OL1M",
        title="An Edition",
        editions={"docs": [{"key": "/books/OL1M", "title": "An Edition"}]},
        ia=["abc"],
        availability={},
    )

    html = render_row(doc, show_librarian_extras=True, highlighting={"subject": ["<em>Fiction</em>"]})

    assert "Work Title" in html
    assert "Orphaned Edition" in html
    assert "<em>Fiction</em>" in html


def test_a_row_without_a_cover_reserves_the_placeholder_size(render_row):
    doc = web.storage(key="/works/OL1W", title="No Cover", editions={"docs": [{"key": "/books/OL1M", "title": "No Cover"}]}, availability={})

    html = render_row(doc)

    assert "avatar_book-sm.png" in html
    assert 'width="84"' in html
    assert 'height="115"' in html


def test_the_preview_dialog_sits_inside_the_first_row(render_row):
    doc = web.storage(key="/books/OL1M", title="A Book", ia=["abook00"], editions={"docs": [{"key": "/books/OL1M", "title": "A Book"}]}, availability={})

    first, second = BeautifulSoup(render_row(doc), "lxml"), BeautifulSoup(render_row(doc), "lxml")

    assert first.select_one("li.searchResultItem #bookPreview") is not None
    assert second.find(id="bookPreview") is None


def test_a_chapter_keeps_a_space_before_the_match(render_row):
    doc = web.storage(
        key="/books/OL1M", title="A Book", ia=["abook00"], editions={"docs": [{"key": "/books/OL1M", "title": "A Book", "ia": ["abook00"]}]}, availability={}
    )

    html = render_row(doc, highlighting={"chapter": ["OL1M | Part One.|<em>Whale</em>|12"]})

    assert BeautifulSoup(html, "lxml").select_one(".srw__chapter span").get_text() == "Part One. Whale"


def test_series_without_a_position_and_caller_html_slots(render_row):
    doc = web.storage(
        key="/works/OL1W",
        title="A Book",
        series_key=["OL1S"],
        series_name=["Discworld"],
        editions={"docs": [{"key": "/books/OL1M", "title": "A Book"}]},
        availability={},
    )

    soup = BeautifulSoup(
        render_row(
            doc,
            attrs=Markup('data-seed="OL1M"'),
            decorations=Markup("<button>Remove</button>"),
            extra=Markup('<span class="meta">Added</span>'),
            rating=Markup('<span class="stars">5</span>'),
            footer="<p>A <em>note</em></p>",
        ),
        "lxml",
    )

    item = soup.select_one("li.searchResultItem")
    assert item["data-seed"] == "OL1M"
    series = item.select_one(".bookseries a.series-chip")
    assert series["href"] == "/series/OL1S/Discworld"
    assert series.get_text(strip=True) == "Discworld"
    assert item.select_one(".decorations button").get_text() == "Remove"
    assert item.select_one(".details .meta").get_text() == "Added"
    assert item.select_one(".stars").get_text() == "5"
    assert item.select_one(".list-books__note em").get_text() == "note"


def test_the_series_chip_gets_its_total_from_the_page(render_row):
    doc = web.storage(
        key="/works/OL1W",
        title="A Book",
        series_key=["OL1L"],
        series_name=["Discworld"],
        series_position=["3"],
        editions={"docs": [{"key": "/books/OL1M", "title": "A Book"}]},
        availability={},
    )

    with_total = BeautifulSoup(render_row(doc, series_totals={"OL1L": 41}), "lxml")
    without = BeautifulSoup(render_row(doc), "lxml")

    assert " ".join(with_total.select_one(".series-chip").get_text().split()) == "#3 of 41 in Discworld"
    assert " ".join(without.select_one(".series-chip").get_text().split()) == "#3 in Discworld"
    series = with_total.select_one('.bookseries [itemprop="isPartOf"]')
    assert series.select_one('meta[itemprop="name"]')["content"] == "Discworld"
    assert series.select_one('link[itemprop="url"]')["href"] == "/series/OL1L/Discworld"


def test_a_book_in_several_series_gets_a_chip_for_each(render_row):
    doc = web.storage(
        key="/works/OL1W",
        title="A Book",
        series_key=["OL1L", "OL2L"],
        series_name=["Land of Oz", "The Oz Famous Forty"],
        series_position=["1", "1"],
        editions={"docs": [{"key": "/books/OL1M", "title": "A Book"}]},
        availability={},
    )

    soup = BeautifulSoup(render_row(doc, series_totals={"OL1L": 14}), "lxml")

    chips = [" ".join(chip.get_text().split()) for chip in soup.select(".bookseries .series-chip")]
    assert chips == ["#1 of 14 in Land of Oz", "#1 in The Oz Famous Forty"]
    assert len(soup.select('.bookseries [itemprop="isPartOf"]')) == 2


def test_on_a_series_page_only_that_series_chip_drops_its_name(render_row):
    doc = web.storage(
        key="/works/OL1W",
        title="A Book",
        series_key=["OL1L", "OL2L"],
        series_name=["Land of Oz", "The Oz Famous Forty"],
        series_position=["1", "1"],
        editions={"docs": [{"key": "/books/OL1M", "title": "A Book"}]},
        availability={},
    )

    soup = BeautifulSoup(render_row(doc, series_totals={"OL1L": 14}, page_series="OL1L"), "lxml")

    chips = [" ".join(chip.get_text().split()) for chip in soup.select(".bookseries .series-chip")]
    assert chips == ["#1 of 14", "#1 in The Oz Famous Forty"]


def test_a_call_block_adds_a_row_beneath_the_result(render_row):
    doc = web.storage(key="/works/OL1W", title="A Book", editions={"docs": [{"key": "/books/OL1M", "title": "A Book"}]}, availability={})
    row = build_search_result_row(doc, user=None, cta=False)
    template = get_jinja_env().from_string(
        '{% from "SearchResultsWork.html.jinja" import search_result %}{% call search_result(row) %}<div class="snippet">match</div>{% endcall %}'
    )

    item = BeautifulSoup(template.render(row=row), "lxml").select_one("li.searchResultItem")

    assert item.select_one(".sri__main > .snippet").get_text() == "match"


def test_caller_text_is_escaped_not_trusted_as_html(render_row):
    doc = web.storage(key="/works/OL1W", title="A Book", editions={"docs": [{"key": "/books/OL1M", "title": "A Book"}]}, availability={})

    decorations = BeautifulSoup(render_row(doc, decorations="Added <b>3</b> times"), "lxml").select_one(".decorations")

    assert decorations.find("b") is None
    assert decorations.get_text() == "Added <b>3</b> times"


def test_the_footer_is_sanitized_even_when_the_caller_did_not(render_row):
    doc = web.storage(key="/works/OL1W", title="A Book", editions={"docs": [{"key": "/books/OL1M", "title": "A Book"}]}, availability={})

    note = BeautifulSoup(render_row(doc, footer='<p onclick="steal()">Hi<script>steal()</script></p>'), "lxml").select_one(".list-books__note")

    assert note.find("script") is None
    assert not note.p.has_attr("onclick")
    assert note.p.get_text() == "Hi"


def test_an_edition_with_an_empty_works_list_is_an_orphan(render_row):
    edition = web.storage(key="/books/OL1M", title="Alone", type={"key": "/type/edition"}, works=[], availability={})
    edition.url = lambda: "/books/OL1M/Alone"
    edition.get_authors = list

    html = render_row(edition, show_librarian_extras=True)

    assert "Orphaned Edition" in html


@pytest.mark.parametrize(("layout", "variant", "on_cover"), [("grid", "icon", True), ("list", "split", False)])
def test_the_shelf_button_carries_the_readers_state(render_row, monkeypatch, layout, variant, on_cover):
    monkeypatch.setitem(web.template.Template.globals, "get_current_user", lambda: web.storage(key="/people/reader"))
    doc = web.storage(key="/works/OL1W", title="A Book", editions={"docs": [{"key": "/books/OL1M", "title": "A Book"}]}, availability={})

    html = render_row(doc, include_dropper=True, layout=layout, reading_states={"/works/OL1W": {"shelf": 2, "rating": 4}})

    item = BeautifulSoup(html, "lxml").select_one("li.searchResultItem")
    (button,) = item.select("ol-shelf-button")
    assert button["variant"] == variant
    assert (button.find_parent(class_="bookcover") is not None) is on_cover
    assert button["user-key"] == "/people/reader"
    assert (button["shelf"], button["rating"]) == ("2", "4")
