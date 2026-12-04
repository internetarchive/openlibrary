"""/import/feeds: who gets in, and what the list shows."""

import datetime as dt
from types import SimpleNamespace

import pytest
import web
from fastapi.testclient import TestClient

from openlibrary.bookworm import registry_admin
from openlibrary.bookworm.registry import FeedRegistry
from openlibrary.core.shell.user import ShellUser
from openlibrary.fastapi import import_feeds

GUTENBERG = {
    "id": 1,
    "provider_name": "project_gutenberg",
    "feed_type": "opds",
    "url": "https://gutenberg.example/opds?a=1&b=2",
    "last_updated": dt.datetime(2026, 11, 2, 9, 30),
    "data": {"id_strategy": "gutenberg", "cursor_style": "modified_since"},
}
# Never harvested, so it has no batch; its name needs escaping.
DRAFT = {"id": 2, "provider_name": "<draft>", "feed_type": "bookdash", "url": "https://draft.example/", "last_updated": None, "data": {"status": "pending"}}


class FakeRegistry:
    """registry_admin's reads, over a fixed set of rows."""

    async def list_feeds(self):
        return [FeedRegistry._from_row(row) for row in (GUTENBERG, DRAFT)]

    async def find_batches(self, feeds):
        return {1: web.storage(batch_id=77, name="project_gutenberg-opds", status_counts={"created": 1200, "failed": 3})}


@pytest.fixture
def registry(monkeypatch):
    fake = FakeRegistry()
    for name in ("list_feeds", "find_batches"):
        monkeypatch.setattr(registry_admin, name, getattr(fake, name))
    return fake


@pytest.fixture
def client(site_page_app, monkeypatch, registry):
    """The pages as an admin sees them, unless ``as_role`` names another role."""
    role = {"now": "admin"}
    shell_user = ShellUser(key="/people/u", created=None, ia_id=None, is_librarian=True, is_super_librarian=True, open_merges_count=0)
    monkeypatch.setattr("openlibrary.fastapi.shared.site_page.load_shell_user", lambda: None if role["now"] == "visitor" else shell_user)
    monkeypatch.setattr(import_feeds, "get_current_user", lambda: SimpleNamespace(is_admin=lambda: role["now"] == "admin"))
    test_client = TestClient(site_page_app(import_feeds.pages), follow_redirects=False)
    test_client.as_role = lambda name: role.update(now=name)  # type: ignore[attr-defined]
    return test_client


@pytest.mark.parametrize("role", ["visitor", "librarian"])
def test_only_admins_get_in(client, role):
    client.as_role(role)
    assert client.get("/import/feeds").status_code == 403


def test_the_list_shows_each_feed_and_its_batch(client):
    response = client.get("/import/feeds")
    assert response.status_code == 200
    html = response.text
    assert "<title>Import Feeds | Open Library</title>" in html
    assert "https://gutenberg.example/opds?a=1&amp;b=2" in html
    assert "&lt;draft&gt;" in html
    assert "<draft>" not in html
    # A row written before status existed is active; connector config and cursor are shown.
    assert "active" in html
    assert "gutenberg, modified_since" in html
    assert "—" in html  # the draft's cursor and batch
    # The batch links to its page, and its bar's segments to the batch filtered by status.
    assert '<a href="/import/batch/77">Batch #77</a>' in html
    assert 'href="/import/batch/77?status=created"\n               title="created: 1,200"' in html
    assert 'href="/import/batch/77?status=failed"' in html
    assert '<span class="batch-table__count">1,203</span>' in html
    assert "--batch-item-count: 1203;" in html
    # The tabs, with Feeds selected.
    assert '<li class="selected">\n            <a data-ol-link-track="BatchImportNav|Feeds" href="/import/feeds">' in html


def test_the_list_reads_nothing_from_webpy_thread_locals(client, webpy_leftovers):
    html = client.get("/import/feeds").text
    assert webpy_leftovers not in html.split('id="contentHead"')[1].split("</table>")[0]
