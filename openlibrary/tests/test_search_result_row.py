"""The search result row, rendered through its Templetor wrapper and Jinja template."""

from unittest.mock import MagicMock

import pytest
import web
from bs4 import BeautifulSoup

from infogami.utils import macro
from openlibrary.core.jinja import render_jinja_template
from openlibrary.plugins.upstream.loan_status import build_loan_status
from openlibrary.plugins.worksearch import results


@pytest.fixture
def render_row(request_context_fixture, monkeypatch):
    request_context_fixture(lang="en")
    macro.load_macros("openlibrary", lazy=True)
    web.ctx.env = web.storage(REQUEST_METHOD="GET", QUERY_STRING="")
    web.ctx.path = web.ctx.fullpath = "/"
    web.ctx.query = ""
    web.ctx.headers = []
    web.template.Template.globals["request"] = web.ctx
    # Neither matters for the rows under test, and the real ones need a request-scoped site.
    monkeypatch.setitem(web.template.Template.globals, "get_current_user", lambda: None)
    monkeypatch.setitem(web.template.Template.globals, "get_book_provider", lambda doc: None)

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
    assert "bookPreview" in html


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


def test_a_partner_book_without_a_readable_acquisition_gets_no_button(request_context_fixture, monkeypatch):
    request_context_fixture(lang="en")
    provider = MagicMock(read_button_context=MagicMock(return_value=None))
    status = build_loan_status({"key": "/books/OL1M", "title": "A Book"}, user=None, book_provider=provider, lending_state="partner")

    html = render_jinja_template(
        "LoanStatus.html.jinja", status=status, datestr=str, datetimestr_utc=str, datetime_from_isoformat=str, get_preserve_intent_attrs=dict
    )

    assert "cta-" not in html
    assert "Learn More" not in html


def test_a_search_row_asks_the_selected_edition_for_its_provider(monkeypatch):
    work = web.storage(key="/works/OL1W", title="A Work", editions={"docs": [{"key": "/books/OL2M", "title": "A Work"}]}, availability={})
    seen = []
    monkeypatch.setattr(results, "get_book_provider", lambda doc: seen.append(doc.get("key")))
    monkeypatch.setattr(results, "build_loan_status", MagicMock())

    results.build_search_result_row(work, cta=True, user=None, book_provider=MagicMock(), redirect_to="", reading_states={})

    assert results.build_loan_status.call_args.kwargs["book_provider"] is None
    assert seen == ["/books/OL2M"]


def test_the_preview_dialog_sits_inside_the_first_row(render_row):
    doc = web.storage(key="/books/OL1M", title="A Book", ia=["abook00"], editions={"docs": [{"key": "/books/OL1M", "title": "A Book"}]}, availability={})

    first, second = BeautifulSoup(render_row(doc), "lxml"), BeautifulSoup(render_row(doc), "lxml")

    assert first.select_one("li.searchResultItem #bookPreview") is not None
    assert second.find(id="bookPreview") is None
