"""`/lists` HTML landing page on FastAPI.

It renders `lists/home.html.jinja`. The shell around the page is tested in
`test_site_page.py`; these test the page's own body.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from openlibrary.fastapi.lists import pages
from openlibrary.plugins.openlibrary import lists_landing

if TYPE_CHECKING:
    from fastapi import FastAPI

BLURB = "One book for each month of the year."


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI]) -> TestClient:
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
def sections(monkeypatch: pytest.MonkeyPatch):
    """Featured and showcase lists come from Solr; the page tests don't query it."""
    monkeypatch.setattr(lists_landing, "get_featured_cards", lambda: [card("/lists/OL1L")])
    monkeypatch.setattr(lists_landing, "get_showcase_cards", lambda: [card("/lists/OL2L")])


def test_lists_page_renders_the_sections(client: TestClient, sections):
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


def test_lists_page_offers_a_members_lists(client: TestClient, sections, monkeypatch: pytest.MonkeyPatch):
    shown = [{"key": "/people/ada/lists/OL9L", "name": "Gardens", "item_count": 12}]
    monkeypatch.setattr(lists_landing, "_your_lists", lambda user: (shown, 7))

    html = client.get("/lists", headers={"x-user": "ada"}).text

    assert '<a class="lists-home-mine__row" href="/people/ada/lists/OL9L">' in html
    assert '<a class="ol-section__link" href="/people/ada/lists">' in html
    assert "See all 7" in html


def test_lists_page_tells_a_member_without_lists_how_to_start(client: TestClient, sections, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(lists_landing, "_your_lists", lambda user: ([], 0))

    html = client.get("/lists", headers={"x-user": "ada"}).text

    assert "made a list yet." in html
    assert '<a class="ol-section__link" href="/people/ada/lists">' not in html


def test_lists_page_does_not_read_webpy_ctx(client: TestClient, sections, webpy_leftovers: str):
    """The page renders without web.py's request state, which a FastAPI request must not touch."""
    response = client.get("/lists")

    assert response.status_code == 200
    assert webpy_leftovers not in response.text
