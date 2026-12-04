"""The search result row, rendered through its Templetor wrapper and Jinja template."""

import pytest
import web

from infogami.utils import macro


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
