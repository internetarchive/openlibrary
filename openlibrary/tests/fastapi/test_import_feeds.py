"""/import/feeds: who gets in, and what the list and the create, edit and delete forms do."""

import datetime as dt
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
    "data": {"id_strategy": "gutenberg", "cursor_style": "modified_since"},
}
# Never harvested, so it has no batch; its name needs escaping.
DRAFT = {"id": 2, "provider_name": "<draft>", "feed_type": "bookdash", "url": "https://draft.example/", "last_updated": None, "data": {"status": "pending"}}
NEW = {
    "provider_name": "lenny",
    "url": "https://lenny.example/opds",
    "feed_type": "opds",
    "status": "pending",
    "id_strategy": "self_link",
    "cursor_style": "modified_since",
}


class FakeRegistry:
    """registry_admin's reads and writes, over a dict of rows."""

    def __init__(self):
        self.rows = {row["id"]: FeedRegistry._from_row(row) for row in (GUTENBERG, DRAFT)}
        self.saved: list[tuple] = []

    async def list_feeds(self):
        return list(self.rows.values())

    async def get_feed(self, feed_id):
        return self.rows.get(feed_id)

    async def find_batches(self, feeds):
        return {1: web.storage(batch_id=77, name="project_gutenberg-opds", status_counts={"created": 1200, "failed": 3})}

    async def create_feed(self, form):
        if any(row.provider_name == form.provider_name and row.url == form.url for row in self.rows.values()):
            return None
        self.saved.append(("create", form.model_dump()))
        return 3

    async def update_feed(self, feed_id, form):
        if any(row.id != feed_id and row.provider_name == form.provider_name and row.url == form.url for row in self.rows.values()):
            return False
        self.saved.append(("update", feed_id, form.model_dump()))
        return True

    async def delete_feed(self, feed_id):
        self.saved.append(("delete", feed_id))


@pytest.fixture
def registry(monkeypatch):
    fake = FakeRegistry()
    for name in ("list_feeds", "get_feed", "find_batches", "create_feed", "update_feed", "delete_feed"):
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


def send(client, method, path):
    return client.request(method, path, data=NEW) if method == "post" else client.request(method, path)


def flash(response) -> str:
    return unquote(response.cookies["flash"])


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/import/feeds"),
        ("get", "/import/feeds/new"),
        ("get", "/import/feeds/1"),
        ("post", "/import/feeds/new"),
        ("post", "/import/feeds/1"),
        ("post", "/import/feeds/1/delete"),
    ],
)
@pytest.mark.parametrize("role", ["visitor", "librarian"])
def test_only_admins_get_in(client, registry, method, path, role):
    client.as_role(role)
    response = send(client, method, path)
    assert response.status_code == 403
    assert registry.saved == []


def test_the_list_shows_each_feed_and_its_batch(client):
    response = client.get("/import/feeds")
    assert response.status_code == 200
    html = response.text
    assert "<title>Import Feeds | Open Library</title>" in html
    assert 'href="/import/feeds/1"' in html
    assert 'href="/import/feeds/2"' in html
    assert "https://gutenberg.example/opds?a=1&amp;b=2" in html
    assert "&lt;draft&gt;" in html
    assert "<draft>" not in html
    # A row written before status existed is active; connector config and cursor are shown.
    assert "active" in html
    assert "gutenberg, modified_since" in html
    assert "—" in html  # the draft's cursor and batch
    # The batch links to its page, and its bar's segments to the batch filtered by status.
    assert 'href="/import/batch/77"' in html
    assert 'href="/import/batch/77?status=created"\n               title="created: 1,200"' in html
    assert 'href="/import/batch/77?status=failed"' in html
    assert '<span class="batch-table__count">1,203</span>' in html
    assert "--batch-item-count: 1203;" in html
    # The tabs, with Feeds selected.
    assert '<li class="selected">\n            <a data-ol-link-track="BatchImportNav|Feeds" href="/import/feeds">' in html


def test_the_list_reads_nothing_from_webpy_thread_locals(client, webpy_leftovers):
    html = client.get("/import/feeds").text
    assert webpy_leftovers not in html.split('id="contentHead"')[1].split("</table>")[0]


def test_create_adds_the_feed_and_goes_back_to_the_list(client, registry):
    response = client.post("/import/feeds/new", data={**NEW, "provider_name": "  lenny  "})
    assert (response.status_code, response.headers["location"]) == (303, "/import/feeds")
    assert "Added the feed." in flash(response)
    assert registry.saved == [("create", NEW)]


def test_create_refuses_a_duplicate_and_keeps_the_form(client, registry):
    response = client.post("/import/feeds/new", data={**NEW, "provider_name": "project_gutenberg", "url": GUTENBERG["url"]})
    assert response.status_code == 400
    assert "already exists" in response.text
    assert 'value="project_gutenberg"' in response.text
    assert registry.saved == []


@pytest.mark.parametrize("field", ["feed_type", "id_strategy", "cursor_style", "status"])
def test_create_refuses_an_unknown_choice(client, registry, field):
    assert client.post("/import/feeds/new", data={**NEW, field: "nonsense"}).status_code == 422
    assert registry.saved == []


def test_create_refuses_a_blank_provider(client, registry):
    assert client.post("/import/feeds/new", data={**NEW, "provider_name": "   "}).status_code == 422
    assert registry.saved == []


def test_the_new_form_posts_to_create(client):
    html = client.get("/import/feeds/new").text
    assert 'action="/import/feeds/new"' in html
    assert "Delete Feed" not in html


def test_the_edit_form_is_filled_in_from_the_feed(client):
    html = client.get("/import/feeds/1").text
    assert 'action="/import/feeds/1"' in html
    assert 'value="project_gutenberg"' in html
    assert "<option selected>gutenberg</option>" in html
    assert "<option selected>modified_since</option>" in html
    assert "<option selected>active</option>" in html
    # Delete is its own POST form.
    assert '<form method="post" action="/import/feeds/1/delete">' in html


def test_edit_saves_the_feed(client, registry):
    response = client.post("/import/feeds/1", data={**NEW, "status": "active"})
    assert (response.status_code, response.headers["location"]) == (303, "/import/feeds")
    assert "Saved the feed." in flash(response)
    assert registry.saved == [("update", 1, {**NEW, "status": "active"})]


def test_edit_refuses_a_duplicate(client, registry):
    response = client.post("/import/feeds/2", data={**NEW, "provider_name": "project_gutenberg", "url": GUTENBERG["url"]})
    assert response.status_code == 400
    assert "already exists" in response.text
    assert registry.saved == []


def test_delete_removes_the_feed(client, registry):
    response = client.post("/import/feeds/2/delete")
    assert (response.status_code, response.headers["location"]) == (303, "/import/feeds")
    assert "Deleted the feed." in flash(response)
    assert registry.saved == [("delete", 2)]


def test_delete_is_never_a_get(client, registry):
    assert client.get("/import/feeds/2/delete").status_code in (404, 405)
    assert registry.saved == []


@pytest.mark.parametrize(("method", "path"), [("get", "/import/feeds/9"), ("post", "/import/feeds/9"), ("post", "/import/feeds/9/delete")])
def test_an_unknown_feed_is_a_404(client, registry, method, path):
    assert send(client, method, path).status_code == 404
    assert registry.saved == []
