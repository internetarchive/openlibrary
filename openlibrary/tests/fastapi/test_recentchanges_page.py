"""`/recentchanges` on FastAPI: its listing, date and kind pages, and the formats it serves.

The change log is read from the mock infobase, as the web.py page reads it from
the real one. The `.json` and `.yml` suffixes and `Accept: application/json`
must answer on the same paths as before.
"""

import datetime as dt
import json

import pytest
import web
import yaml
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


@pytest.fixture
def today() -> dt.date:
    """The year and month the fixture's changes fall in."""
    return dt.date.today()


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


def test_kind_page_filters_the_log(client, changes):
    response = client.get("/recentchanges/edit-book")

    assert response.status_code == 200
    assert "fixed the title" in response.text
    assert "welcome" not in response.text


def test_date_pages_filter_the_log(client, changes, today):
    year = client.get(f"/recentchanges/{today:%Y}")
    month = client.get(f"/recentchanges/{today:%Y}/{today:%m}")

    assert year.status_code == month.status_code == 200
    assert "fixed the title" in year.text
    assert "fixed the title" in month.text

    empty = client.get("/recentchanges/1999")
    assert "fixed the title" not in empty.text


def test_date_and_kind_page_filters_the_log(client, changes, today):
    response = client.get(f"/recentchanges/{today:%Y}/{today:%m}/{today:%d}/edit-book")

    assert response.status_code == 200
    assert "fixed the title" in response.text
    assert "welcome" not in response.text


def test_json_keeps_its_path_and_shape(client, changes):
    response = client.get("/recentchanges.json")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    result = json.loads(response.text)
    assert [change["kind"] for change in result] == ["new-account", "edit-book"]
    assert result[1]["comment"] == "fixed the title"


def test_yml_keeps_its_path_and_shape(client, changes):
    response = client.get("/recentchanges.yml")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/x-yaml"
    result = yaml.safe_load(response.text)
    assert [change["kind"] for change in result] == ["new-account", "edit-book"]


def test_date_and_kind_pages_keep_their_json_and_yml_paths(client, changes, today):
    for path in (f"/recentchanges/{today:%Y}.json", "/recentchanges/edit-book.json", f"/recentchanges/{today:%Y/%m/%d}/edit-book.json"):
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/json"
        assert json.loads(response.text)

    response = client.get(f"/recentchanges/{today:%Y}/{today:%m}.yml")
    assert response.status_code == 200
    assert yaml.safe_load(response.text)


def test_accept_header_asks_for_json(client, changes):
    response = client.get("/recentchanges", headers={"accept": "application/json"})

    assert response.headers["content-type"] == "application/json"
    assert [change["kind"] for change in json.loads(response.text)] == ["new-account", "edit-book"]


def test_json_query_limits_and_filters(client, changes):
    response = client.get("/recentchanges.json", params={"limit": "1", "offset": "1"})
    assert [change["kind"] for change in json.loads(response.text)] == ["edit-book"]

    # As in web.py, an unusable limit falls back to the default instead of failing the request.
    fallback = client.get("/recentchanges.json", params={"limit": "many"})
    assert len(json.loads(fallback.text)) == 2


def test_text_query_makes_json_plain_text(client, changes):
    response = client.get("/recentchanges.json", params={"text": "true"})

    assert response.headers["content-type"] == "text/plain"
    assert json.loads(response.text)


def test_goto_redirects_to_the_change(client, changes):
    change = next(change for change in changes if change["kind"] == "edit-book")
    changed_at = dt.datetime.fromisoformat(change["timestamp"]).date()

    response = client.get(f"/recentchanges/goto/{change['id']}")

    assert response.status_code == 302
    assert response.headers["location"] == f"/recentchanges/{changed_at:%Y/%m/%d}/edit-book/{change['id']}"


@pytest.mark.parametrize("path", ["/recentchanges/a/b", "/recentchanges/1999/99", "/recentchanges/goto/9999", "/recentchanges/goto/not-a-number"])
def test_unknown_paths_are_404_pages(client, changes, path):
    response = client.get(path)

    assert response.status_code == 404
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert f"{path} does not exist." in response.text
    assert f"<title>{path} is not found | Open Library</title>" in response.text


class Admin:
    def is_admin(self):
        return True


def test_admin_ip_page_links_to_the_admin_view(client, changes, monkeypatch):
    admin = Admin()
    monkeypatch.setattr(recentchanges_module, "get_current_user", lambda: admin)

    response = client.get("/recentchanges", params={"ip": "127.0.0.1"})

    assert 'href="/admin/ip/127.0.0.1"' in response.text


def test_ip_page_has_no_admin_link_for_visitors(client, changes):
    response = client.get("/recentchanges", params={"ip": "127.0.0.1"})

    assert "Admin view" not in response.text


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
