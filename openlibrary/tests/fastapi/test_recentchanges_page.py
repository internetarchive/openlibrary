"""`/recentchanges` on FastAPI: the listing page.

The change log is read from the mock infobase, as the web.py page reads it from
the real one.
"""

import pytest
import web
from fastapi.testclient import TestClient

from openlibrary.fastapi import recentchanges as recentchanges_module
from openlibrary.fastapi.recentchanges import pages, render_listing
from openlibrary.utils.request_context import RequestContextVars, req_context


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
def client(site_page_app, mock_site, monkeypatch):
    monkeypatch.setattr(recentchanges_module, "site", FixedSite(mock_site))
    # The shell's fake site is a visitor, which is who sees a change's IP.
    monkeypatch.setattr(recentchanges_module, "get_current_user", lambda: None)
    return TestClient(site_page_app(pages), follow_redirects=False)


def test_listing_renders_the_change_log(client, changes):
    response = client.get("/recentchanges")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    html = response.text
    assert "<title>Recent Changes | Open Library</title>" in html
    assert "fixed the title" in html
    assert '<a href="/books/OL1M"' in html
    # One table for each tab: humans, bots, everything.
    assert [f'<div id="{anchor}">' in html for anchor in ("humans", "bots", "all")] == [True, True, True]


def test_listing_reads_nothing_from_webpy(client, changes, webpy_leftovers):
    response = client.get("/recentchanges")

    assert response.status_code == 200
    assert webpy_leftovers not in response.text


def test_ip_query_shows_a_single_table(client, changes):
    response = client.get("/recentchanges", params={"ip": "127.0.0.1"})

    assert response.status_code == 200
    assert "<ol-tabs" not in response.text


def test_page_two_links_back_to_the_newer_page(client, changes):
    response = client.get("/recentchanges", params={"page": "2"})

    assert response.status_code == 200
    assert 'href="/recentchanges?page=1#humans"' in response.text


def test_webpy_handler_renders_the_fastapi_body(client, changes, mock_site):
    """Until web.py's handler is retired, both servers render the same page body."""
    # Imported here, not at collection: importing this module before `upstream.code` would leave
    # `upstream.code.history` registered over its `history` mode.
    from openlibrary.plugins.upstream import recentchanges as webpy_recentchanges  # noqa: PLC0415

    web.ctx.path = "/recentchanges"
    web.ctx.homepath = ""
    web.ctx.encoding = None
    web.ctx.env = web.ctx.environ = web.storage()
    # web.py's middleware sets this per request; the handler is called directly here.
    req_context.set(RequestContextVars(None, "test", "en", True, False))

    result = webpy_recentchanges.index().render()

    assert result.title == "Recent Changes"
    assert str(result) == render_listing({}, "/recentchanges", {})


def test_a_change_without_a_comment_shows_no_comment(client, mock_site):
    mock_site.changesets.clear()
    mock_site.save_many([{"key": "/books/OL1M", "type": {"key": "/type/edition"}, "title": "A Book"}], action="edit-book")

    assert "None" not in client.get("/recentchanges").text


def test_ip_query_links_admins_to_the_ip_page(client, changes, monkeypatch):
    assert "Admin view" not in client.get("/recentchanges", params={"ip": "127.0.0.1"}).text

    admin = web.storage(is_admin=lambda: True)
    monkeypatch.setattr(recentchanges_module, "get_current_user", lambda: admin)
    monkeypatch.setattr(recentchanges_module, "get_blocked_ips", list)

    assert 'href="/admin/ip/127.0.0.1"' in client.get("/recentchanges", params={"ip": "127.0.0.1"}).text
