"""The shared /works and /books edit pages on FastAPI."""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from openlibrary.core import tags as core_tags
from openlibrary.fastapi import book_edit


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
        self.subtitle = None
        self.description = None
        self.publishers = []
        self.publish_places = []
        self.publish_date = None
        self.copyright_date = None
        self.edition_name = None
        self.series = []
        self.scorecard = None
        self.providers = []
        self.contributors = []
        self.by_statement = None
        self.languages = []
        self.translation_of = None
        self.translated_from = []
        self.notes = None
        self.other_titles = []
        self.physical_format = ""
        self.number_of_pages = None
        self.pagination = None
        self.weight = None
        self.physical_dimensions = None
        self.first_sentence = None
        self.works = []
        self.edition_count = 1
        self.revision = 1
        self.last_modified = dt.datetime(2026, 1, 1)
        self.created = dt.datetime(2025, 1, 1)
        self.type = SimpleNamespace(key=type_key)
        self.authors = []
        self.excerpts = []
        self.subject_people = []
        self.subject_places = []
        self.subject_times = []
        self.comment_ = None
        self.links = []
        self.author_names = []
        self.redirect = None

    def get(self, key, default=None):
        return super().get(key, default)

    def get_authors(self):
        return []

    def get_identifiers(self):
        return FakeIdentifiers()

    def get_classifications(self):
        return FakeIdentifiers()

    def get_table_of_contents(self):
        return None

    def get_toc_text(self):
        return ""

    def get_weight(self):
        return None

    def get_physical_dimensions(self):
        return None

    def is_solr_data_outdated(self):
        return False

    def get_subjects(self):
        return []

    def get_cover_url(self, size):
        return None

    def get_cover_aspect_ratio(self):
        return None

    def get_links(self):
        return []

    def url(self, suffix="", **params):
        return self.key + "/" + self.title.replace(" ", "_") + suffix


@pytest.fixture
def edit_page(site_page_app, monkeypatch):
    work = FakeThing("/works/OL1W", "/type/work", "The Work")
    edition = FakeThing("/books/OL1M", "/type/edition", "The Edition")
    work.works = [edition]
    edition.works = [work]

    class StubSite:
        allow_write = True

        def get(self, key, revision=None):
            if key == work.key:
                return work
            if key == edition.key:
                return edition
            if key == "/config/edition":
                return SimpleNamespace(classifications=[], roles=[])
            return None

        def can_write(self, key):
            return self.allow_write

        def things(self, query):
            return []

        def get_many(self, keys):
            return []

    monkeypatch.setattr(book_edit, "site", SimpleNamespace(get=StubSite))
    monkeypatch.setattr(core_tags, "site", SimpleNamespace(get=StubSite))
    monkeypatch.setattr(book_edit, "get_identifier_config", lambda kind: SimpleNamespace(identifiers=[], classifications=[], roles=[]))
    monkeypatch.setattr(book_edit, "get_recaptcha", lambda: None)
    monkeypatch.setattr(book_edit, "vue_component_html", lambda *a, **kw: "")
    monkeypatch.setattr(book_edit, "tag_choices", lambda *a, **kw: [])
    monkeypatch.setattr(book_edit, "tag_picker", lambda *a, **kw: {"options": [], "selected": [], "suggested": {}})
    monkeypatch.setattr(book_edit, "work_tag_keys", lambda *a, **kw: [])
    monkeypatch.setattr(book_edit, "work_tag_summary", lambda work: [])
    monkeypatch.setattr(book_edit, "is_nonfiction", lambda work: False)
    monkeypatch.setattr(
        book_edit.accounts,
        "get_current_user",
        lambda: SimpleNamespace(
            key="/people/alice",
            displayname="Alice",
            is_librarian=lambda: True,
            is_admin=lambda: True,
            is_super_librarian_or_higher=lambda: True,
            is_librarian_or_higher=lambda: True,
            can_edit_ocaid=lambda: True,
        ),
    )
    client = TestClient(site_page_app(book_edit.pages))
    return work, edition, client


def test_the_work_edit_form_renders(edit_page):
    work, _edition, client = edit_page

    response = client.get(work.url("/edit"))

    assert response.status_code == 200
    assert "Work Details" in response.text
    assert 'name="work--title"' in response.text


def test_the_edition_edit_form_renders(edit_page):
    _work, edition, client = edit_page

    response = client.get(edition.url("/edit"))

    assert response.status_code == 200
    assert "This Edition" in response.text
    assert 'name="edition--title"' in response.text


def test_a_user_without_write_access_is_refused(edit_page):
    work, _edition, client = edit_page
    type(book_edit.site.get()).allow_write = False
    try:
        response = client.get(work.url("/edit"))
        assert response.status_code == 403
    finally:
        type(book_edit.site.get()).allow_write = True


def test_saving_redirects_to_the_page(edit_page, monkeypatch):
    work, _edition, client = edit_page
    saved = []
    monkeypatch.setattr(book_edit, "SaveBookHelper", lambda work, edition: SimpleNamespace(save=saved.append))
    monkeypatch.setattr(book_edit, "is_spam", lambda *a, **kw: False)

    response = client.post("/works/OL1W/edit", data={"work--title": "The Work", "_save": ""}, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == work.url()
    assert saved
    assert saved[0]["work--title"] == "The Work"
