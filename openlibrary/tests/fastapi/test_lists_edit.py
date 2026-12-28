"""`/people/{username}/lists/add` and `/{list_id}/edit` on FastAPI."""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from openlibrary.fastapi import lists as fastapi_lists
from openlibrary.plugins.openlibrary.lists import SpamListError


class FakeList:
    key = "/people/testuser/lists/OL1L"
    name = "My List"
    description = "A list."
    comment_ = "a comment"
    type = SimpleNamespace(key="/type/list")

    def url(self, suffix=""):
        return self.key + suffix

    seeds: ClassVar[list] = [
        {"key": "/works/OL1W", "position": "1", "notes": "first"},
        "love",
    ]


@pytest.fixture
def list_page(site_page_app, monkeypatch):
    page = SimpleNamespace(list=FakeList(), can_write=True, saved=None)
    page.list.name = "My List"

    class StubSite:
        def can_write(self, key):
            return page.can_write

        def get(self, key):
            return page.list if key == page.list.key else None

        seq = SimpleNamespace(next_value=lambda name: 7)

    monkeypatch.setattr(fastapi_lists, "site", SimpleNamespace(get=StubSite))
    page.save = MagicMock(side_effect=lambda record, list_key, list_id, comment: "/people/testuser/lists/OL7L")
    monkeypatch.setattr(fastapi_lists, "save_list_record", page.save)
    page.client = TestClient(site_page_app(fastapi_lists.pages, fastapi_lists.router))
    return page


def test_the_add_form_renders(list_page):
    response = list_page.client.get("/people/testuser/lists/add")

    assert response.status_code == 200
    html = response.text
    assert "<title>Create a list | Open Library</title>" in html
    assert 'name="name"' in html
    assert 'name="description"' in html
    assert 'class="mia__add"' in html
    assert "Create new list" in html


def test_the_add_form_prefills_seeds_from_query(list_page):
    response = list_page.client.get("/people/testuser/lists/add?seeds=OL1W,OL2W")

    assert response.status_code == 200
    html = response.text
    assert 'data-key="/works/OL1W"' in html
    assert 'data-key="/works/OL2W"' in html


def test_the_edit_form_renders_the_list_and_its_seeds(list_page):
    response = list_page.client.get("/people/testuser/lists/OL1L/edit")

    assert response.status_code == 200
    html = response.text
    assert "<title>Editing list: My List | Open Library</title>" in html
    assert 'value="My List"' in html
    assert "A list." in html
    assert 'data-key="/works/OL1W"' in html
    assert "first" in html
    assert 'href="/people/testuser/lists/OL1L?m=history"' in html


def test_a_user_without_write_access_is_refused(list_page):
    list_page.can_write = False

    response = list_page.client.get("/people/testuser/lists/OL1L/edit")

    assert response.status_code == 403
    assert "Permission denied." in response.text


def test_a_missing_list_is_404(list_page):
    response = list_page.client.get("/people/testuser/lists/OL2L/edit")

    assert response.status_code == 404


def test_creating_a_list_saves_it_and_redirects(list_page):
    response = list_page.client.post(
        "/people/testuser/lists/add",
        data={"name": "New List", "description": "d", "seeds--0--thing--key": "/works/OL1W", "seeds--0--notes": "n"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["Location"] == "/people/testuser/lists/OL7L"
    record = list_page.save.call_args.args[0]
    assert record.name == "New List"
    assert record.seeds[0]["thing"]["key"] == "/works/OL1W"
    assert record.seeds[0]["notes"] == "n"


def test_editing_a_list_saves_it_and_redirects(list_page):
    response = list_page.client.post(
        "/people/testuser/lists/OL1L/edit",
        data={"name": "Renamed", "description": "d"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert list_page.save.call_args.args[1] == "/people/testuser/lists/OL1L"


def test_a_missing_name_is_a_400(list_page):
    list_page.save.side_effect = ValueError("A list name is required.")

    response = list_page.client.post("/people/testuser/lists/add", data={"name": ""})

    assert response.status_code == 400


def test_a_spam_list_shows_the_message_page(list_page):
    list_page.save.side_effect = SpamListError("spam")

    response = list_page.client.post("/people/testuser/lists/add", data={"name": "spam"})

    assert response.status_code == 200
    assert "Something went wrong. Please try again later." in response.text


def test_a_json_create_returns_the_key(list_page):
    response = list_page.client.post("/people/testuser/lists/add", json={"name": "New List", "seeds": []})

    assert response.status_code == 200
    assert response.json() == {"key": "/people/testuser/lists/OL7L"}


def test_the_embed_page_renders_the_list(list_page, monkeypatch):
    class FakeAuthor:
        name = "Alice"

        def url(self):
            return "/authors/OL1A"

    class FakeDoc:
        def get_ebook_info(self):
            return {}

        def get_authors(self):
            return [FakeAuthor()]

    class FakeSeed:
        type = "work"
        document = FakeDoc()
        url = "/works/OL1W"
        title = "A Work"

        def get_cover(self):
            return None

    list_page.list.get_seeds = lambda sort=True: [FakeSeed()]
    list_page.list.seeds = [1]
    list_page.list.get_owner = lambda: None
    list_page.list.description = ""

    response = list_page.client.get("/people/testuser/lists/OL1L/embed")

    assert response.status_code == 200
    html = response.text
    assert "<title>My List | Open Library</title>" in html
    assert "A Work" in html
    assert "/authors/OL1A" in html
    assert 'class="mybooks-menu"' not in html


def test_the_feed_renders_the_editions(list_page, monkeypatch):
    class Change:
        timestamp = dt.datetime(2026, 1, 1, 12)
        comment = "Changed"
        author = None

    class Edition:
        title = "A Book"
        key = "/books/OL1M"

        def url(self):
            return "/books/OL1M/A_Book"

        recent_changeset = Change()

    list_page.list.get_editions = lambda: [Edition()]
    list_page.list.load_changesets = lambda editions: None
    list_page.list.last_update = dt.datetime(2026, 1, 1, 12)

    response = list_page.client.get("/people/testuser/lists/OL1L/feeds/updates.atom")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/atom+xml")
    assert "A Book" in response.text
    assert "Changed" in response.text


def test_the_preview_is_png(list_page, monkeypatch):
    monkeypatch.setattr(fastapi_lists, "render_list_preview_image", lambda key: b"png-bytes")

    response = list_page.client.get("/people/testuser/lists/OL1L/preview.png")

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == b"png-bytes"
