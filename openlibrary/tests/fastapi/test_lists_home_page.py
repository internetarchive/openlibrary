"""`/lists` HTML landing page on FastAPI.

It renders `lists/home.html.jinja`, as does the web.py handler until ops routes
/lists to FastAPI in production. The shell around the page is tested in
`test_site_page.py`; these test the page's own body.
"""

import pytest
from fastapi.testclient import TestClient

from infogami.utils.context import context
from openlibrary.core.jinja import get_jinja_env, render_jinja_template
from openlibrary.fastapi.lists import pages
from openlibrary.plugins.openlibrary import lists as legacy_lists
from openlibrary.plugins.openlibrary import lists_landing
from openlibrary.plugins.openlibrary.lists_landing import landing_context

BLURB = "One book for each month of the year."


@pytest.fixture
def client(site_page_app) -> TestClient:
    return TestClient(site_page_app(pages))


def card(key, **overrides):
    return {
        "key": key,
        "name": f"List {key}",
        "blurb": BLURB,
        "owner_key": "/people/ada",
        "owner_name": "Ada",
        "counts": {"books": 12, "authors": 0, "subjects": 0, "other": 0},
        "covers": [{"url": "/cover.jpg", "title": "A book", "author": "Ann Author", "href": "/works/OL1W"}],
    } | overrides


@pytest.fixture
def sections(monkeypatch):
    """Featured and showcase lists come from Solr; the page tests don't query it."""
    monkeypatch.setattr(lists_landing, "get_featured_cards", lambda: [card("/lists/OL1L")])
    monkeypatch.setattr(lists_landing, "get_showcase_cards", lambda: [card("/lists/OL2L")])


def test_lists_page_renders_the_sections(client, sections):
    response = client.get("/lists")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    html = response.text
    assert "<title>Lists | Open Library</title>" in html
    assert '<body class="full-width' in html
    assert "/static/build/css/page-lists-home.css" in html
    assert html.count('<a class="ol-card__link" href="/lists/OL1L">') == 1
    assert html.count('<a class="ol-card__link" href="/lists/OL2L">') == 1
    assert html.count('action="/search/lists"') == 2


def test_lists_page_offers_a_members_lists(client, sections, monkeypatch):
    shown = [{"key": "/people/ada/lists/OL9L", "name": "Gardens", "item_count": 12}]
    monkeypatch.setattr(lists_landing, "_your_lists", lambda user: (shown, 7))

    html = client.get("/lists", headers={"x-user": "ada"}).text

    assert '<a class="lists-home-mine__row" href="/people/ada/lists/OL9L">' in html
    assert '<a class="ol-section__link" href="/people/ada/lists">' in html
    assert "See all 7" in html


def test_lists_page_tells_a_member_without_lists_how_to_start(client, sections, monkeypatch):
    monkeypatch.setattr(lists_landing, "_your_lists", lambda user: ([], 0))

    html = client.get("/lists", headers={"x-user": "ada"}).text

    assert "made a list yet." in html
    assert '<a class="ol-section__link" href="/people/ada/lists">' not in html


def test_webpy_handler_renders_the_fastapi_body(monkeypatch, sections, request_context_fixture):
    """Until web.py's handler is retired, both servers render the same page body."""
    request_context_fixture(lang="en")
    # web.py's request sets up the icon macro; outside it, stub what the page draws with.
    monkeypatch.setitem(get_jinja_env().globals, "icon", lambda *args, **kwargs: "")
    monkeypatch.setitem(context, "bodyclass", [])
    monkeypatch.delitem(context, "cssfile", raising=False)  # unset, as at the start of a request
    monkeypatch.setattr(legacy_lists, "get_current_user", lambda: None)

    result = legacy_lists.lists_home().GET()

    assert result.title == "Lists"  # web.py's layout reads the title from here
    assert context.cssfile == "lists-home"
    assert context.bodyclass == ["full-width"]
    assert str(result) == render_jinja_template("lists/home.html.jinja", **landing_context(None))


def test_lists_page_does_not_read_webpy_ctx(client, sections, webpy_leftovers):
    """The page renders without web.py's request state, which a FastAPI request must not touch."""
    response = client.get("/lists")

    assert response.status_code == 200
    assert webpy_leftovers not in response.text
