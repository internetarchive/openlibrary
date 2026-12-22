"""/authors/OL{author_id}A on FastAPI: the author page and its JSON/YAML formats."""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from openlibrary.fastapi import authors as fastapi_authors
from openlibrary.plugins.worksearch.code import SearchResponse


class FakePage(dict):
    def __init__(self):
        super().__init__(
            key="/authors/OL1A",
            name="Jane Austen",
            bio="A novelist.",
            birth_date="1775",
            death_date="1817",
            links=[],
            alternate_names=[],
            remote_ids={},
        )
        self.key = "/authors/OL1A"
        self.last_modified = dt.datetime(2026, 1, 1)
        self.created = dt.datetime(2025, 1, 1)
        self.remote_ids = {}
        self.revision = 3
        self.versions = []
        self.saved = []
        self.type = SimpleNamespace(key="/type/author")

    def dict(self):
        return dict(self)

    def url(self):
        return "/authors/OL1A/Jane_Austen"

    def get_books(self, **kwargs):
        return SearchResponse(facet_counts={}, sort="editions", docs=[], num_found=0, solr_select="", raw_resp={})

    def get_readable_book_count(self, q=""):
        return 0

    def wikidata(self, fetch_missing=False, bust_cache=False):
        return None

    def get_photo_url(self, size):
        return None

    def get_photo_aspect_ratio(self):
        return None

    def get_most_recent_change(self):
        return None

    def foaf_agent(self):
        return "Person"

    def is_fake_record(self):
        return False

    def update(self, data):
        self.update_data = data

    def _save(self, comment=None):
        self.saved.append(comment)


@pytest.fixture
def author_page(site_page_app, monkeypatch):
    page = FakePage()
    page.can_write = True

    class StubSite:
        def get(self, key, revision=None):
            return page if key == page.key else None

        def versions(self, query):
            return page.versions

        def can_write(self, key):
            return page.can_write

        def new(self, key, data):
            return FakePage()

    monkeypatch.setattr(fastapi_authors, "site", SimpleNamespace(get=StubSite))
    reader = SimpleNamespace(
        key="/people/admin",
        is_librarian_or_higher=lambda: True,
        is_super_librarian_or_higher=lambda: True,
        is_admin=lambda: True,
        is_librarian=lambda: True,
    )
    monkeypatch.setattr(fastapi_authors.accounts, "get_current_user", lambda: reader)
    monkeypatch.setattr(fastapi_authors, "shelf_button_for", lambda page, **kwargs: "")
    client = TestClient(site_page_app(fastapi_authors.router, fastapi_authors.pages))
    return page, client


def test_the_author_page_renders(author_page):
    page, client = author_page

    response = client.get(page.url())

    assert response.status_code == 200
    html = response.text
    assert "<title>Jane Austen | Open Library</title>" in html
    assert "Jane Austen" in html
    assert "A novelist." in html
    assert 'href="/authors/OL1A.json"' in html


def test_the_bare_url_redirects_to_the_name(author_page):
    _page, client = author_page

    response = client.get("/authors/OL1A", follow_redirects=False)

    assert response.status_code == 301
    assert response.headers["Location"] == "/authors/OL1A/Jane_Austen"


def test_the_json_format_returns_the_author_record(author_page):
    _page, client = author_page

    response = client.get("/authors/OL1A/Jane_Austen.json")

    assert response.status_code == 200
    assert response.json()["name"] == "Jane Austen"


def test_a_missing_author_is_404(author_page):
    _page, client = author_page

    response = client.get("/authors/OL2A/Nobody")

    assert response.status_code == 404


def test_history_lists_revisions(author_page):
    _page, client = author_page

    response = client.get("/authors/OL1A/Jane_Austen?m=history")

    assert response.status_code == 200
    assert "History of edits to" in response.text
    assert "<title>Jane Austen | Open Library</title>" in response.text


def test_diff_renders(author_page):
    _page, client = author_page

    response = client.get("/authors/OL1A/Jane_Austen?m=diff")

    assert response.status_code == 200
    assert "Diff on /authors/OL1A | Open Library" in response.text


def test_the_edit_form_renders(author_page):
    _page, client = author_page

    response = client.get("/authors/OL1A/Jane_Austen/edit")

    assert response.status_code == 200
    assert "Edit Author" in response.text
    assert 'name="author--name"' in response.text
    assert 'name="author--bio"' in response.text


def test_a_user_without_write_access_is_refused(author_page):
    page, client = author_page
    page.can_write = False

    response = client.get("/authors/OL1A/Jane_Austen/edit")

    assert response.status_code == 403


def test_saving_an_author_redirects(author_page):
    page, client = author_page

    response = client.post(
        "/authors/OL1A/Jane_Austen/edit",
        data={"author--name": "Jane Austen", "author--bio": "Bio", "_save": ""},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert page.saved == [None]


def test_the_rdf_format_returns_rdf(author_page):
    _page, client = author_page

    response = client.get("/authors/OL1A/Jane_Austen.rdf")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/rdf+xml")
    assert "foaf:Person" in response.text


def test_the_photo_page_renders(author_page):
    _page, client = author_page

    response = client.get("/authors/OL1A/photo")

    assert response.status_code == 200
    assert "ol-cover-manager" in response.text
