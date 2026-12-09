"""/import/feeds: who gets in, what the list shows, and the force re-import action."""

import datetime as dt
import re
from types import SimpleNamespace
from urllib.parse import unquote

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
    "updated": dt.datetime(2026, 11, 3, 4, 0),
    "data": {"id_strategy": "gutenberg", "cursor_style": "modified_since"},
}
# Never harvested, so it has no batch; its name needs escaping.
DRAFT = {
    "id": 2,
    "provider_name": "<draft>",
    "feed_type": "bookdash",
    "url": "https://draft.example/",
    "last_updated": None,
    "updated": dt.datetime(2026, 10, 1),
    "data": {"status": "pending"},
}


class FakeRegistry:
    """registry_admin, over a fixed set of rows."""

    def __init__(self):
        self.reset: list[int] = []

    async def list_feeds(self):
        return [FeedRegistry._from_row(row) for row in (GUTENBERG, DRAFT)]

    async def get_feed(self, feed_id):
        return next((FeedRegistry._from_row(row) for row in (GUTENBERG, DRAFT) if row["id"] == feed_id), None)

    async def reset_feed(self, feed):
        self.reset.append(feed.id)
        return 1203

    async def find_batches(self, feeds):
        return {1: web.storage(batch_id=77, name="project_gutenberg-opds", status_counts={"created": 1200, "failed": 3})}


@pytest.fixture
def registry(monkeypatch):
    fake = FakeRegistry()
    for name in ("list_feeds", "get_feed", "find_batches", "reset_feed"):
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


@pytest.mark.parametrize(("method", "path"), [("get", "/import/feeds"), ("post", "/import/feeds/1/reimport")])
@pytest.mark.parametrize("role", ["visitor", "librarian"])
def test_only_admins_get_in(client, registry, role, method, path):
    client.as_role(role)
    assert client.request(method, path).status_code == 403
    assert registry.reset == []


def test_the_list_shows_each_feed_and_its_batch(client):
    response = client.get("/import/feeds")
    assert response.status_code == 200
    html = response.text
    assert "<title>Import Feeds | Open Library</title>" in html
    # The URL sits under the provider's name.
    assert 'project_gutenberg\n                        <div class="feed-table__url">https://gutenberg.example/opds?a=1&amp;b=2</div>' in html
    assert "&lt;draft&gt;" in html
    assert "<draft>" not in html
    # A row written before status existed is active.
    assert '<span class="feed-status feed-status--active">Active</span>' in html
    assert '<span class="feed-status feed-status--pending">Pending</span>' in html
    # The connector config isn't shown.
    assert "modified_since" not in html
    assert "<td>November 3, 2026</td>" in html  # row updated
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


def test_each_row_has_a_reimport_menu_in_a_post_form(client):
    html = client.get("/import/feeds").text
    assert re.search(r'<form class="feed-actions"\s+method="post"\s+action="/import/feeds/1/reimport">', html)
    assert 'aria-label="Actions for project_gutenberg"' in html
    assert 'aria-label="Actions for &lt;draft&gt;"' in html
    assert 'items=\'[{"label": "Force full re-import", "value": "reimport"}]\'' in html
    assert '<template id="feed-reimport-confirm">' in html


def test_reimport_resets_the_feed_and_goes_back_to_the_list(client, registry):
    response = client.post("/import/feeds/1/reimport")
    assert (response.status_code, response.headers["location"]) == (303, "/import/feeds")
    assert "Cleared 1203 records. project_gutenberg will be fully re-imported on its next harvest." in unquote(response.cookies["flash"])
    assert registry.reset == [1]


def test_reimport_is_never_a_get(client, registry):
    assert client.get("/import/feeds/1/reimport").status_code in (404, 405)
    assert registry.reset == []


def test_reimport_of_an_unknown_feed_is_a_404(client, registry):
    assert client.post("/import/feeds/9/reimport").status_code == 404
    assert registry.reset == []


@pytest.mark.parametrize(
    ("now", "last", "next_"),
    [
        # Just before :17 the last tick is the previous one; at and after it, this one.
        (dt.datetime(2026, 12, 4, 6, 16, 59), dt.datetime(2026, 12, 4, 0, 17), dt.datetime(2026, 12, 4, 6, 17)),
        (dt.datetime(2026, 12, 4, 6, 17), dt.datetime(2026, 12, 4, 6, 17), dt.datetime(2026, 12, 4, 12, 17)),
        (dt.datetime(2026, 12, 4, 6, 18), dt.datetime(2026, 12, 4, 6, 17), dt.datetime(2026, 12, 4, 12, 17)),
        # After 18:17 the next tick is tomorrow's first; before 00:17 the last was yesterday's.
        (dt.datetime(2026, 12, 4, 18, 18), dt.datetime(2026, 12, 4, 18, 17), dt.datetime(2026, 12, 5, 0, 17)),
        (dt.datetime(2026, 12, 31, 23, 59), dt.datetime(2026, 12, 31, 18, 17), dt.datetime(2027, 1, 1, 0, 17)),
        (dt.datetime(2026, 12, 5, 0, 5), dt.datetime(2026, 12, 4, 18, 17), dt.datetime(2026, 12, 5, 0, 17)),
    ],
)
def test_harvest_ticks(now, last, next_):
    assert import_feeds.harvest_ticks(now) == (last, next_)


def test_the_list_shows_the_last_and_next_scheduled_harvest(client, monkeypatch):
    monkeypatch.setattr(import_feeds, "harvest_ticks", lambda now: (now - dt.timedelta(hours=2), now + dt.timedelta(hours=4)))
    html = client.get("/import/feeds").text
    assert "Last harvest 2 hours ago · Next harvest in 4 hours" in html
    assert re.search(r'title="Every 6 hours at :17 UTC\. Last: \d{4}-\d\d-\d\d \d\d:\d\d UTC; next: \d{4}-\d\d-\d\d \d\d:\d\d UTC\."', html)
