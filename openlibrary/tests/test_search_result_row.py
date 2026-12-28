"""The search result row, rendered through its Templetor wrapper and Jinja template."""

import httpx
import pytest
import requests
import web
from bs4 import BeautifulSoup
from markupsafe import Markup

from infogami.utils import macro
from openlibrary.book_providers import EbookAccess
from openlibrary.core import lending
from openlibrary.core.jinja import get_jinja_env, render_jinja_macro
from openlibrary.plugins.upstream.models import Author, Edition, Work
from openlibrary.plugins.worksearch import results
from openlibrary.plugins.worksearch.results import build_search_result_row
from openlibrary.utils.request_context import site as request_site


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


def _solr_doc(**edition) -> web.storage:
    return web.storage(key="/works/OL1W", title="A Book", editions=[web.storage(key="/books/OL2M", title="A Book", **edition)], availability={})


def test_learn_more_opens_the_edition_the_row_shows(render_row):
    item = BeautifulSoup(render_row(_solr_doc(), cta=True), "lxml").select_one("li.searchResultItem")

    learn_more = item.select_one('[data-ol-link-track="CTAClick|LearnMore"]')
    assert learn_more["href"] == item.select_one(".booktitle a")["href"] == "/works/OL1W/A_Book?edition=key%3A/books/OL2M"


@pytest.fixture
def languages(monkeypatch):
    names = {
        "/languages/eng": "English",
        "/languages/tur": "Turkish",
        "/languages/fre": "French",
        "/languages/ger": "German",
        "/languages/und": "Undetermined",
    }
    monkeypatch.setattr(results, "convert_iso_to_marc", {"en": "eng", "fr": "fre"}.get)
    monkeypatch.setattr(results, "get_language", names.get)
    monkeypatch.setattr(results, "get_language_name", lambda key, user_lang: names[key])


@pytest.mark.parametrize(
    ("lang", "edition", "language_filter", "expected"),
    [
        ("en", {"ebook_access": "borrowable", "language": ["tur"]}, [], "Turkish"),
        ("en", {"ebook_access": "public", "language": ["tur", "fre", "ger"]}, [], "Turkish, French, …"),
        ("en", {"ebook_access": "borrowable", "language": ["tur", "eng"]}, [], None),
        ("fr", {"ebook_access": "borrowable", "language": ["eng"]}, [], "English"),
        ("en", {"ebook_access": "printdisabled", "language": ["tur"]}, [], None),
        ("en", {"ebook_access": "no_ebook", "language": ["tur"]}, [], None),
        ("en", {"ebook_access": "borrowable"}, [], None),
        ("en", {"ebook_access": "borrowable", "language": ["und"]}, [], None),
        ("en", {"ebook_access": "borrowable", "language": ["xyz"]}, [], None),
        ("en", {"ebook_access": "borrowable", "language": ["tur"]}, ["tur"], None),
        ("en", {"ebook_access": "borrowable", "language": ["eng"]}, ["eng", "tur"], "English"),
        ("en", {"ebook_access": "borrowable", "language": ["tur"]}, None, None),
    ],
)
def test_names_the_language_of_a_readable_copy(request_context_fixture, languages, lang, edition, language_filter, expected):
    request_context_fixture(lang=lang)

    row = build_search_result_row(_solr_doc(**edition), user=None, cta=False, language_filter=language_filter)

    assert row.readable_languages == expected


def test_a_print_disabled_reader_can_read_print_disabled_copies(request_context_fixture, languages):
    request_context_fixture(lang="en", print_disabled=True)

    row = build_search_result_row(_solr_doc(ebook_access="printdisabled", language=["tur"]), user=None, cta=False, language_filter=[])

    assert row.readable_languages == "Turkish"


def test_readable_label_compares_preferred_lang_and_translates_in_ui_lang(request_context_fixture, monkeypatch):
    names = {
        "/languages/eng": {"en": "English", "fr": "Anglais"},
        "/languages/gre": {"en": "Greek", "fr": "Grec"},
    }
    monkeypatch.setattr(results, "convert_iso_to_marc", {"en": "eng", "el": "gre", "fr": "fre"}.get)
    monkeypatch.setattr(results, "get_language", names.get)
    monkeypatch.setattr(results, "get_language_name", lambda key, user_lang: names[key][user_lang])

    request_context_fixture(lang="en", preferred_lang="el")
    # Matches the reader's preferred book language (Greek) -> no warning label.
    assert build_search_result_row(_solr_doc(ebook_access="borrowable", language=["gre"]), user=None, cta=False, language_filter=[]).readable_languages is None
    # Different from preferred book language -> labelled in the UI language (English).
    assert (
        build_search_result_row(_solr_doc(ebook_access="borrowable", language=["eng"]), user=None, cta=False, language_filter=[]).readable_languages == "English"
    )


def test_the_language_label_sits_by_the_button(request_context_fixture, languages):
    request_context_fixture(lang="en")
    row = build_search_result_row(_solr_doc(ebook_access="borrowable", language=["tur"]), user=None, language_filter=[])
    template = get_jinja_env().from_string('{% from "SearchResultsWork.html.jinja" import search_result %}{{ search_result(row) }}')

    label = BeautifulSoup(template.render(row=row), "lxml").select_one(".searchResultItemCTA .searchResultItemCTA__language")

    assert label.get_text() == "Readable in Turkish"


class _NoSite:
    """A site that fails the test on any request: rows must be built from data already loaded."""

    def __getattr__(self, name):
        pytest.fail(f"a row used the site: {name}")

    def _get_backreferences(self, thing):
        # As on Open Library, where only works and authors have backreferences: reading a missing field
        # of one loads its type document, while an edition's missing field costs nothing.
        if thing.type.key in ("/type/work", "/type/author"):
            pytest.fail(f"a row queried {thing.key}'s backreferences")
        return {}


class _Reader(web.storage):
    def is_printdisabled(self):
        return False


@pytest.fixture
def no_io(request_context_fixture, monkeypatch):
    """Fail on the reader, site, availability or network lookups a row could make."""
    request_context_fixture(lang="en")
    macro.load_macros("openlibrary", lazy=True)
    token = request_site.set(_NoSite())
    monkeypatch.setattr(web.ctx, "site", _NoSite(), raising=False)
    monkeypatch.setattr("openlibrary.accounts.get_current_user", lambda: pytest.fail("a row looked the reader up"))
    for name in ("get_availability", "get_availability_async", "add_availability_async"):
        monkeypatch.setattr(lending, name, lambda *a, **k: pytest.fail("a row looked availability up"))
    monkeypatch.setattr(requests.Session, "request", lambda *a, **k: pytest.fail("a row made an HTTP request"))
    monkeypatch.setattr(httpx.Client, "send", lambda *a, **k: pytest.fail("a row made an HTTP request"))
    monkeypatch.setattr(httpx.AsyncClient, "send", lambda *a, **k: pytest.fail("a row made an HTTP request"))
    yield
    request_site.reset(token)


def _solr_work(i: int) -> web.storage:
    return web.storage(
        key=f"/works/OL{i}W",
        title=f"Work {i}",
        author_name=["Jane Doe"],
        author_key=["OL1A"],
        editions={"docs": [{"key": f"/books/OL{i}M", "title": f"Work {i}", "ia": [f"work{i}"]}]},
        availability={"status": "borrow_available", "is_lendable": True, "available_to_borrow": True, "identifier": f"work{i}"},
    )


def _infogami_work(i: int) -> Work:
    site = _NoSite()
    author = Author(site, "/authors/OL1A", {"key": "/authors/OL1A", "type": web.storage(key="/type/author"), "name": "Jane Doe"})
    data = {"key": f"/works/OL{i}W", "type": web.storage(key="/type/work"), "title": f"Work {i}", "authors": [web.storage(author=author)]}
    return Work(site, f"/works/OL{i}W", data)


def _infogami_edition(i: int) -> Edition:
    """A full-text hit's edition, with its work and authors loaded as `preload_works_and_authors` leaves them."""
    data = {
        "key": f"/books/OL{i}M",
        "type": web.storage(key="/type/edition"),
        "title": f"Edition {i}",
        "ocaid": f"edition{i}",
        "works": [_infogami_work(i)],
        "authors": [],
    }
    return Edition(_NoSite(), f"/books/OL{i}M", data)


@pytest.mark.parametrize("make_doc", [_solr_work, _infogami_edition])
def test_a_row_looks_nothing_up(no_io, make_doc):
    """The page does the lookups once; building and rendering a row adds none."""
    reader = _Reader(key="/people/reader")
    row = build_search_result_row(make_doc(1), user=reader, include_dropper=True, reading_states={}, seq_index=1, show_title_year=True)

    html = render_jinja_macro("SearchResultsWork.html.jinja", "search_result", row=row)

    assert html.count('<li class="searchResultItem') == 1


def test_a_row_lets_the_browser_check_its_editions_solr_availability(render_row):
    """A list or carousel row built from Solr's ebook_access carries the placeholders load-availability.js swaps in."""
    doc = web.storage(key="/works/OL1W", title="A Book", editions=[web.storage(key="/books/OL2M", title="A Book", ia=["lentscan"], ebook_access="borrowable")])
    lending.add_ebook_access_availability([lending.edition_or_work(doc)])

    item = BeautifulSoup(render_row(doc, cta=True), "lxml").select_one("li.searchResultItem")

    assert {t["data-ol-availability"] for t in item.select('template[data-ol-load-availability="lentscan"]')} == {"waitlist", "checkedout"}


def test_a_shelf_row_offers_the_works_best_scan_for_an_unlendable_shelved_edition(render_row):
    shelved = web.storage(key="/books/OL2M", title="A Book", ia=["printdisabledscan"], ebook_access="printdisabled")
    doc = web.storage(key="/works/OL1W", title="A Book", ia=["bestscan", "printdisabledscan"], ebook_access="borrowable", editions=[shelved])
    lending.add_ebook_access_availability([doc])
    doc.availability["openlibrary_work"] = "OL1W"

    item = BeautifulSoup(render_row(doc, cta=True), "lxml").select_one("li.searchResultItem")

    assert item.select_one('a[href^="/borrow/ia/bestscan"]')
    assert len(item.select('template[data-ol-load-availability="bestscan"][data-ol-work="OL1W"]')) == 2


def test_a_list_rows_edition_lets_the_browser_check_its_solr_availability(render_row):
    """A list's edition seed is a database record; its availability comes in beside it."""
    edition = _infogami_edition(1)
    availability = lending.get_ebook_access_availability("edition1", EbookAccess.BORROWABLE)

    item = BeautifulSoup(render_row(edition, cta=True, availability=availability), "lxml").select_one("li.searchResultItem")

    assert item.select('template[data-ol-load-availability="edition1"]')
