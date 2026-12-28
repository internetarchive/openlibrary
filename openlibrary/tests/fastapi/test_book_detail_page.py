"""The shared /works and /books HTML pages on FastAPI."""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from openlibrary.fastapi import book_pages
from openlibrary.plugins.upstream.code import BookPageContext


class FakeIdentifiers:
    def multi_items(self):
        return []

    def values(self):
        return []


class FakeThing(dict):
    def __init__(self, key, type_key, title):
        super().__init__(key=key, title=title)
        self.key = key
        self.title = title
        self.type = SimpleNamespace(key=type_key)
        self.subtitle = None
        self.description = None
        self.publishers = []
        self.publish_date = None
        self.languages = []
        self.first_publish_year = 2000
        self.edition_count = 1
        self.revision = 3
        self.last_modified = dt.datetime(2026, 1, 1)
        self.created = dt.datetime(2025, 1, 1)
        self.availability = {}
        self.ocaid = None
        self.works = []
        self.links = []
        self.excerpts = []
        self.original_languages = []
        self.first_sentence = None
        self.wikipedia = None
        self.identifiers = {}
        self.subjects = []
        self.subject_people = []
        self.subject_places = []
        self.subject_times = []
        self.edition_name = None
        self.contributors = []
        self.source_records = []
        self.series = []
        self.volumes = []
        self.author_names = []
        self.physical_format = ""
        self.number_of_pages = None
        self.pagination = None
        self.physical_dimensions = None
        self.weight = None
        self.by_statement = None
        self.translation_of = None
        self.translated_from = None
        self.copyright_date = None
        self.volume = None
        self.other_titles = []
        self.notes = None
        self.first_publish_date = None
        self.providers = []
        self.scorecard = None

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

    def dict(self):
        return dict(self)

    def get_authors(self):
        return []

    def get_primary_series(self):
        return None

    def get_rating_stats(self):
        return {}

    def get_num_users_by_bookshelf(self):
        return {}

    def get_users_rating(self, username):
        return None

    def get_users_notes(self, username, edition_id):
        return None

    def get_users_observations(self, username):
        return {}

    def get_related_books_subjects(self):
        return []

    def get_sorted_editions(self, **kwargs):
        return self.works  # type: ignore[return-value]

    def get_identifiers(self):
        return FakeIdentifiers()

    def get_classifications(self):
        return FakeIdentifiers()

    def get_table_of_contents(self):
        return None

    def get_cover_url(self, size):
        return None

    def get_cover_aspect_ratio(self):
        return None

    def get_isbn13(self):
        return None

    def get_isbn10(self):
        return None

    def get_physical_dimensions_display(self):
        return ""

    def get_weight_display(self):
        return ""

    def get_subjects(self):
        return []

    def get_links(self):
        return []

    def is_fake_record(self):
        return False

    def url(self, suffix="", **params):
        return self.key + "/" + self.title.replace(" ", "_") + suffix

    @property
    def wp_citation_fields(self):
        raise KeyError


@pytest.fixture
def book_page(site_page_app, monkeypatch):
    work = FakeThing("/works/OL1W", "/type/work", "The Work")
    edition = FakeThing("/books/OL1M", "/type/edition", "The Edition")
    work.works = [edition]
    edition.works = [work]
    work.get_sorted_editions = lambda **kwargs: [edition]
    edition.get_sorted_editions = lambda **kwargs: [edition]
    ctx = BookPageContext(
        work=work,
        edition=edition,
        editions=[edition],
        editions_limit=None,
        previews=[],
        show_observations=False,
        lending_state="locate",
        fill_slots={},
    )

    class StubSite:
        def get(self, key, revision=None):
            if key == work.key:
                return work
            if key == edition.key:
                return edition
            return None

        def versions(self, query):
            return []

    monkeypatch.setattr(book_pages, "site", SimpleNamespace(get=StubSite))
    monkeypatch.setattr(book_pages, "prepare_book_page", lambda page, params, user: ctx)
    monkeypatch.setattr(book_pages, "get_observation_metrics_sync", lambda key: {})
    monkeypatch.setattr(book_pages, "_render_affiliate_links", lambda *a, **kw: "")
    monkeypatch.setattr(book_pages, "get_recent_author", lambda page: None)
    monkeypatch.setattr(book_pages, "shelf_button_for", lambda *a, **kw: "")
    monkeypatch.setattr(book_pages, "vue_component_html", lambda *a, **kw: "")
    monkeypatch.setattr(book_pages, "_query_carousel", lambda **kw: "")
    monkeypatch.setattr(book_pages.accounts, "get_current_user", lambda: None)
    client = TestClient(site_page_app(book_pages.router, book_pages.pages))
    return work, edition, client


def test_the_work_page_renders(book_page):
    work, _edition, client = book_page

    response = client.get(work.url())

    assert response.status_code == 200
    assert "The Work" in response.text
    assert 'data-lending-state="locate"' in response.text


def test_the_bare_work_url_redirects_to_the_title(book_page):
    _work, _edition, client = book_page

    response = client.get("/works/OL1W", follow_redirects=False)

    assert response.status_code == 301
    assert response.headers["location"] == "/works/OL1W/The_Work"


def test_the_edition_page_renders(book_page):
    _work, edition, client = book_page

    response = client.get(edition.url())

    assert response.status_code == 200
    assert "The Edition" in response.text


def test_history_renders(book_page):
    _work, _edition, client = book_page

    response = client.get("/works/OL1W/The_Work?m=history")

    assert response.status_code == 200
    assert "History of edits to" in response.text


def test_edit_redirects_to_the_edit_page(book_page):
    work, _edition, client = book_page

    response = client.get("/works/OL1W/The_Work?m=edit", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == work.url("/edit")


def test_the_book_json_redirects_to_the_title(book_page):
    _work, _edition, client = book_page

    response = client.get("/books/OL1M.json", follow_redirects=False)

    assert response.status_code == 301
    assert response.headers["location"] == "/books/OL1M/The_Edition.json"


def test_the_book_json_returns_the_edition(book_page):
    _work, _edition, client = book_page

    response = client.get("/books/OL1M/The_Edition.json")

    assert response.status_code == 200
    assert response.json()["title"] == "The Edition"


def test_the_book_rdf_returns_rdf(book_page):
    _work, _edition, client = book_page

    response = client.get("/books/OL1M/The_Edition.rdf")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/rdf+xml")
    assert "<dcterms:title>The Edition</dcterms:title>" in response.text


def test_diff_renders(book_page):
    _work, _edition, client = book_page

    response = client.get("/works/OL1W/The_Work?m=diff")

    assert response.status_code == 200
    assert "Diff on /works/OL1W" in response.text
