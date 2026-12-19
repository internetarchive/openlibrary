"""The My Books home, notes and reviews pages."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from openlibrary.fastapi import mybooks as fastapi_mybooks

COUNTS = {"notes": 0, "observations": 0, "currently-reading": 0, "want-to-read": 0, "already-read": 0, "stopped-reading": 0}


@pytest.fixture
def mybooks_page(site_page_app, monkeypatch):
    page = SimpleNamespace(notes=[], observations=[])

    class FakeMyBooks:
        def __init__(self, username, key):
            self.username = username
            self.key = key
            self.user = SimpleNamespace(key=f"/people/{username}", displayname="Test User")
            self.me = None
            self.is_my_page = True
            self.is_public = False
            self.is_subscribed = -1
            self.lists = []
            self.counts = dict(COUNTS)
            self.current_goal = None
            self.component_times = {}
            self.readlog = MagicMock()

        def get_pending_action_banner(self, cookie=None):
            return ""

    class StubSite:
        def get(self, key):
            return page.user_doc if key == "/people/testuser" else None

    class FakeBooknotes:
        def __init__(self, user):
            pass

        def get_notes(self, page=1):
            return page_notes

        def get_observations(self, page=1):
            return page_observations

    page.user_doc = SimpleNamespace(key="/people/testuser")
    page_notes = []
    page_observations = []
    page.user_doc = SimpleNamespace(key="/people/testuser", displayname="Test User")

    monkeypatch.setattr(fastapi_mybooks, "MyBooksTemplate", FakeMyBooks)
    monkeypatch.setattr(fastapi_mybooks, "PatronBooknotes", FakeBooknotes)
    monkeypatch.setattr(fastapi_mybooks, "build_mybooks_docs", lambda mb, s3_cookie=None: {})
    monkeypatch.setattr(
        "openlibrary.plugins.openlibrary.partials.get_book_carousel_data",
        lambda **kw: SimpleNamespace(show=False, title="", url="", key="", config_json="", cards=[], count=None, shelf=None, layout="ol-carousel"),
    )
    monkeypatch.setattr(fastapi_mybooks, "site", SimpleNamespace(get=StubSite))
    monkeypatch.setattr(fastapi_mybooks.accounts, "get_current_user", lambda: None)
    page.client = TestClient(site_page_app(fastapi_mybooks.pages))
    return page


def test_the_home_page_renders(mybooks_page):
    response = mybooks_page.client.get("/people/testuser/books")

    assert response.status_code == 200
    assert "<title>My Books | Open Library</title>" in response.text
    assert 'class="mybooks-menu"' in response.text


def test_notes_renders_the_empty_state(mybooks_page):
    response = mybooks_page.client.get("/people/testuser/books/notes")

    assert response.status_code == 200
    assert "No notes found." in response.text


def test_reviews_renders_the_empty_state(mybooks_page):
    response = mybooks_page.client.get("/people/testuser/books/observations")

    assert response.status_code == 200
    assert "No observations found." in response.text
