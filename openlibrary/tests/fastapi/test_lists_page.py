"""`/people/{username}/lists`: a patron's lists, in the My Books layout."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from openlibrary.core.lists.model import ListPreview
from openlibrary.fastapi import lists as fastapi_lists

COUNTS = {
    "followers": 0,
    "following": 0,
    "want-to-read": 0,
    "currently-reading": 0,
    "already-read": 0,
    "stopped-reading": 0,
    "notes": 0,
    "observations": 0,
}


class FakeList:
    def __init__(self, preview: ListPreview):
        self.preview = preview
        self.key = preview.key
        self.name = preview.name
        self.seeds: list = []

    def card(self, current_user_key=None):
        return self.preview


def _preview(name="My List", key="/people/testuser/lists/OL1L", description="<p>A list.</p>", item_count=2):
    return ListPreview(
        key=key,
        name=name,
        cover_url="/static/images/icons/avatar_book-sm.png",
        owner_key="/people/testuser",
        owner_name="Test User",
        is_owner=True,
        item_count=item_count,
        modified="Jan 1, 2026",
        description_html=description,
    )


@pytest.fixture
def lists_page(site_page_app, monkeypatch):
    page = SimpleNamespace(user=None, lists=[], changes=[], me=None, is_my_page=False)
    page.user = SimpleNamespace(key="/people/testuser", displayname="Test User", get_lists=lambda: page.lists)

    class FakeMyBooks:
        def __init__(self, username: str, key: str) -> None:
            self.username = username
            self.key = key
            self.user = page.user
            self.me = page.me
            self.is_my_page = page.is_my_page
            self.is_public = True
            self.is_subscribed = -1
            self.lists = page.lists
            self.counts = dict(COUNTS)
            self.current_goal = None

        def get_pending_action_banner(self, cookie=None):
            return ""

    class StubSite:
        def get(self, key):
            return page.user if key == page.user.key else None

        def recentchanges(self, query):
            assert query == {"author": page.user.key, "limit": 5}
            return page.changes

    monkeypatch.setattr(fastapi_lists, "MyBooksTemplate", FakeMyBooks)
    monkeypatch.setattr(fastapi_lists, "site", SimpleNamespace(get=StubSite))
    page.client = TestClient(site_page_app(fastapi_lists.pages))
    return page


def test_the_page_lists_the_patrons_lists(lists_page):
    lists_page.lists = [FakeList(_preview())]

    response = lists_page.client.get("/people/testuser/lists")

    assert response.status_code == 200
    html = response.text
    assert "<title>Lists (1) | Open Library</title>" in html
    assert 'href="/people/testuser/lists/OL1L"' in html
    assert "My List" in html
    assert "2 items" in html
    assert "Last modified Jan 1, 2026" in html
    assert "A list." in html
    assert 'class="mybooks-menu"' in html


def test_an_owner_without_lists_is_told_how_to_create_one(lists_page):
    lists_page.is_my_page = True
    lists_page.me = SimpleNamespace(key="/people/testuser")

    response = lists_page.client.get("/people/testuser/lists")

    assert "You haven't created any lists yet." in response.text
    assert 'href="/help/faq/reading-log#lists"' in response.text


def test_a_visitor_gets_the_other_readers_empty_message(lists_page):
    response = lists_page.client.get("/people/testuser/lists")

    assert "This reader hasn't created any lists yet." in response.text
    assert "You haven't created any lists yet." not in response.text


def test_an_unknown_member_is_404(lists_page):
    lists_page.user = SimpleNamespace(key="/people/someone", displayname="Someone", get_lists=list)

    response = lists_page.client.get("/people/testuser/lists")

    assert response.status_code == 404
    assert "404 - Page Not Found" in response.text


def test_recent_activity_is_shown(lists_page):
    lists_page.changes = [MagicMock(kind="edit-book", timestamp="2026-01-01", author=None, ip="127.0.0.1")]

    response = lists_page.client.get("/people/testuser/lists")

    assert response.status_code == 200
    assert "Recent Activity" in response.text
