"""/authors/OL{author_id}A on FastAPI: the author page and its YAML format."""

from __future__ import annotations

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
        self.last_modified = None
        self.remote_ids = {}

    def url(self):
        return "/authors/OL1A/Jane_Austen"

    def get_books(self, **kwargs):
        return SearchResponse(facet_counts={}, sort="editions", docs=[], num_found=0, solr_select="", raw_resp={})

    def get_readable_book_count(self, q=""):
        return 0

    def wikidata(self, fetch_missing=False):
        return None

    def get_photo_url(self, size):
        return None

    def get_photo_aspect_ratio(self):
        return None

    def get_most_recent_change(self):
        return None

    def is_fake_record(self):
        return False


@pytest.fixture
def author_page(site_page_app, monkeypatch):
    page = FakePage()

    class StubSite:
        def get(self, key):
            return page if key == page.key else None

    monkeypatch.setattr(fastapi_authors, "site", SimpleNamespace(get=StubSite))
    monkeypatch.setattr(fastapi_authors.accounts, "get_current_user", lambda: None)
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


def test_the_yaml_format_returns_the_author_record(author_page):
    _page, client = author_page

    response = client.get("/authors/OL1A/Jane_Austen.yml")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/x-yaml; charset=utf-8"
    assert "name: Jane Austen" in response.text


def test_a_missing_author_is_404(author_page):
    _page, client = author_page

    response = client.get("/authors/OL2A/Nobody")

    assert response.status_code == 404
