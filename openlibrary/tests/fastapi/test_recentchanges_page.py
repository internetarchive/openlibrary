"""`/recentchanges` on FastAPI: the listing page.

The change log is read from the mock infobase, as the web.py page reads it from
the real one.
"""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
import web
from fastapi.testclient import TestClient

from openlibrary.core.jinja import render_jinja_template
from openlibrary.fastapi import recentchanges as recentchanges_module
from openlibrary.fastapi.recentchanges import pages

if TYPE_CHECKING:
    from fastapi import FastAPI


class FixedSite:
    """``site.get()`` for the page under test, so its reads don't depend on the shell's fake site."""

    def __init__(self, site):
        self._site = site

    def get(self):
        return self._site


@pytest.fixture
def changes(mock_site):
    """One edition edit and one account creation, as the change log sees them."""
    # The fixture's type documents were saved before these; they aren't part of the log the page shows.
    mock_site.changesets.clear()
    mock_site.save_many(
        [{"key": "/books/OL1M", "type": {"key": "/type/edition"}, "title": "A Book"}],
        action="edit-book",
        comment="fixed the title",
    )
    mock_site.save_many(
        [{"key": "/people/reader", "type": {"key": "/type/user"}}],
        action="new-account",
        comment="welcome",
    )
    return mock_site.changesets


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI], mock_site, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(recentchanges_module, "site", FixedSite(mock_site))
    # The shell's fake site is a visitor, which is who sees a change's IP.
    monkeypatch.setattr(recentchanges_module, "get_current_user", lambda: None)
    return TestClient(site_page_app(pages), follow_redirects=False)


def test_listing_renders_the_change_log(client: TestClient, changes):
    response = client.get("/recentchanges")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    html = response.text
    assert "<title>Recent Changes | Open Library</title>" in html
    assert "fixed the title" in html
    assert '<a href="/books/OL1M"' in html
    # One table for each tab: humans, bots, everything.
    assert [f'<div id="{anchor}">' in html for anchor in ("humans", "bots", "all")] == [True, True, True]


def test_record_links_keep_the_root_path(client: TestClient, changes, mock_site):
    mock_site.save_many([{"key": "/books/OL1M", "type": {"key": "/type/edition"}, "title": "A Better Book"}], action="edit-book")
    client = TestClient(client.app, root_path="/ol")

    html = client.get("/recentchanges").text

    assert '<a href="/ol/books/OL1M"' in html
    assert 'href="/ol/books/OL1M?m=diff&amp;b=2"' in html


def test_listing_reads_nothing_from_webpy(client: TestClient, changes, webpy_leftovers: str):
    response = client.get("/recentchanges")

    assert response.status_code == 200
    assert webpy_leftovers not in response.text


def test_ip_query_shows_a_single_table(client: TestClient, changes):
    response = client.get("/recentchanges", params={"ip": "127.0.0.1"})

    assert response.status_code == 200
    assert "<ol-tabs" not in response.text


def test_page_two_links_back_to_the_newer_page(client: TestClient, changes):
    response = client.get("/recentchanges", params={"page": "2"})

    assert response.status_code == 200
    assert 'href="/recentchanges?page=1#humans"' in response.text


def test_a_change_without_a_comment_shows_no_comment(client: TestClient, mock_site):
    mock_site.changesets.clear()
    mock_site.save_many([{"key": "/books/OL1M", "type": {"key": "/type/edition"}, "title": "A Book"}], action="edit-book")

    assert "None" not in client.get("/recentchanges").text


def test_ip_query_links_admins_to_the_ip_page(client: TestClient, changes, monkeypatch: pytest.MonkeyPatch):
    params = {"ip": "127.0.0.1"}
    assert "Admin view" not in client.get("/recentchanges", params=params).text

    monkeypatch.setattr(recentchanges_module, "get_current_user", lambda: web.storage(is_admin=lambda: True))
    monkeypatch.setattr(recentchanges_module, "get_blocked_ips", list)

    assert 'href="/admin/ip/127.0.0.1"' in client.get("/recentchanges", params=params, headers={"x-user": "admin"}).text


@pytest.mark.parametrize("author", [None, SimpleNamespace(url=lambda: "/authors/OL1A", name="<b>Ann</b>")])
def test_added_book_comment_links_escaped_titles(author, request_context_fixture):
    request_context_fixture(lang="en")
    change = SimpleNamespace(
        get_work=lambda: SimpleNamespace(url=lambda: "/works/OL1W", title="<script>1</script>"),
        get_edition=lambda: SimpleNamespace(url=lambda: "/books/OL1M", publishers=[], publish_date=None),
        get_author=lambda: author,
    )
    html = render_jinja_template("recentchanges/add-book/comment.html.jinja", change=change, truncate=lambda text, limit: text).strip()

    expected = 'Added <a href="/books/OL1M">Unknown publisher</a> edition of <a href="/works/OL1W">&lt;script&gt;1&lt;/script&gt;</a>'
    if author:
        expected += ', and added a new author <a href="/authors/OL1A">&lt;b&gt;Ann&lt;/b&gt;</a>'
    assert html == expected + "."
