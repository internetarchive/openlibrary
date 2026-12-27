"""GET /isbn/... and /ISBN/... on FastAPI."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from openlibrary.core.shell.user import ShellUser
from openlibrary.fastapi import isbn as fastapi_isbn


@pytest.fixture
def isbn_client(site_page_app, monkeypatch):
    def fake_from_isbn(isbn_or_asin, high_priority=False, allow_import=False):
        return SimpleNamespace(key="/books/OL1M")

    monkeypatch.setattr(fastapi_isbn.Edition, "from_isbn", fake_from_isbn)
    return TestClient(site_page_app(fastapi_isbn.pages))


def test_an_isbn_redirects_to_the_edition(isbn_client):
    response = isbn_client.get("/isbn/9780306406157", follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == "/books/OL1M"


@pytest.mark.parametrize("encoding", fastapi_isbn.ENCODINGS)
def test_the_encoding_suffix_is_preserved(isbn_client, monkeypatch, encoding):
    seen = []

    def fake_from_isbn(isbn_or_asin, high_priority=False, allow_import=False):
        seen.append(isbn_or_asin)
        return SimpleNamespace(key="/books/OL1M")

    monkeypatch.setattr(fastapi_isbn.Edition, "from_isbn", fake_from_isbn)

    response = isbn_client.get(f"/isbn/9780306406157.{encoding}", follow_redirects=False)

    assert response.status_code == 302
    assert seen == ["9780306406157"]
    assert response.headers["location"] == f"/books/OL1M.{encoding}"


@pytest.mark.parametrize(
    ("path", "headers", "expected"),
    [
        ("/isbn/9780306406157.rdf", {"accept": "application/json"}, "/books/OL1M"),
        ("/isbn/9780306406157.json", {"accept": "application/json"}, "/books/OL1M.json"),
        ("/isbn/9780306406157", {"accept": "application/json"}, "/books/OL1M"),
        ("/isbn/9780306406157.rdf", {"accept": "text/html, application/json;q=0.9"}, "/books/OL1M.rdf"),
        ("/isbn/9780306406157.json", {"accept": "text/html, application/json;q=0.9"}, "/books/OL1M.json"),
    ],
)
def test_the_accept_header_follows_infogami_encoding(isbn_client, path, headers, expected):
    response = isbn_client.get(path, headers=headers, follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == expected


def test_head_ignores_the_accept_header(isbn_client):
    response = isbn_client.head("/isbn/9780306406157.json", headers={"accept": "application/json"}, follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == "/books/OL1M.json"


def test_suffix_is_stripped_before_canonicalization_when_accept_wins(isbn_client, monkeypatch):
    seen = []

    def fake_from_isbn(isbn_or_asin, high_priority=False, allow_import=False):
        seen.append(isbn_or_asin)
        return SimpleNamespace(key="/books/OL1M")

    monkeypatch.setattr(fastapi_isbn.Edition, "from_isbn", fake_from_isbn)

    response = isbn_client.get("/isbn/9780306406157.marcxml", headers={"accept": "application/json"}, follow_redirects=False)

    assert seen == ["9780306406157"]
    assert response.headers["location"] == "/books/OL1M"


def test_the_uppercase_route_works(isbn_client):
    response = isbn_client.get("/ISBN/9780306406157", follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == "/books/OL1M"


def test_query_params_are_preserved_without_high_priority(isbn_client):
    response = isbn_client.get("/isbn/9780306406157?high_priority=true&v=1", follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == "/books/OL1M?v=1"


@pytest.mark.parametrize("query", ["x=", "v=1&x=", "flag", "x=.json"])
def test_blank_query_params_are_preserved(isbn_client, query):
    response = isbn_client.get(f"/isbn/9780306406157?{query}", follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == f"/books/OL1M?{query}"


def test_the_isbn_is_canonicalized(isbn_client, monkeypatch):
    seen = []

    def fake_from_isbn(isbn_or_asin, high_priority=False, allow_import=False):
        seen.append(isbn_or_asin)
        return SimpleNamespace(key="/books/OL1M")

    monkeypatch.setattr(fastapi_isbn.Edition, "from_isbn", fake_from_isbn)

    isbn_client.get("/isbn/978-0-306-40615-7", follow_redirects=False)

    assert seen == ["9780306406157"]


def test_an_asin_is_not_canonicalized(isbn_client, monkeypatch):
    seen = []

    def fake_from_isbn(isbn_or_asin, high_priority=False, allow_import=False):
        seen.append(isbn_or_asin)
        return SimpleNamespace(key="/books/OL1M")

    monkeypatch.setattr(fastapi_isbn.Edition, "from_isbn", fake_from_isbn)

    isbn_client.get("/isbn/B000FC1PZQ", follow_redirects=False)

    assert seen == ["B000FC1PZQ"]


def test_high_priority_is_passed_through(isbn_client, monkeypatch):
    seen = []

    def fake_from_isbn(isbn_or_asin, high_priority=False, allow_import=False):
        seen.append(high_priority)

    monkeypatch.setattr(fastapi_isbn.Edition, "from_isbn", fake_from_isbn)

    isbn_client.get("/isbn/9780306406157?high_priority=true", follow_redirects=False)

    assert seen == [True]


def test_an_unknown_isbn_is_a_404_page(isbn_client, monkeypatch):
    monkeypatch.setattr(fastapi_isbn.Edition, "from_isbn", lambda **kwargs: None)

    response = isbn_client.get("/isbn/9780306406157")

    assert response.status_code == 404
    assert "404 - Page Not Found" in response.text
    assert "/isbn/9780306406157 does not exist." in response.text


def test_an_unknown_isbn_404_shares_the_user_with_the_shell(isbn_client, monkeypatch):
    loads = []

    def fake_load_shell_user():
        loads.append(1)
        return ShellUser(
            key="/people/bob",
            displayname="bob",
            created=None,
            ia_id=None,
            is_librarian=False,
            is_super_librarian=False,
            open_merges_count=0,
        )

    monkeypatch.setattr("openlibrary.fastapi.shared.site_page.load_shell_user", fake_load_shell_user)
    monkeypatch.setattr(fastapi_isbn.Edition, "from_isbn", lambda **kwargs: None)

    response = isbn_client.get("/isbn/9780306406157", headers={"x-user": "bob"})

    assert response.status_code == 404
    assert 'data-user-key="/people/bob"' in response.text
    assert len(loads) == 1


def test_an_anonymous_unknown_isbn_404_skips_the_user_lookup(isbn_client, monkeypatch):
    loads = []
    monkeypatch.setattr("openlibrary.fastapi.shared.site_page.load_shell_user", lambda: loads.append(1))
    monkeypatch.setattr(fastapi_isbn.Edition, "from_isbn", lambda **kwargs: None)

    response = isbn_client.get("/isbn/9780306406157")

    assert response.status_code == 404
    assert loads == []


@pytest.mark.parametrize("path", ["/isbn/", "/isbn/123", "/ISBN/123", "/isbn/123456789.json"])
def test_short_segments_render_the_generic_404_without_a_lookup(isbn_client, monkeypatch, path):
    def fail(**kwargs):
        raise AssertionError("a short path must not reach Edition.from_isbn")

    monkeypatch.setattr(fastapi_isbn.Edition, "from_isbn", fail)

    response = isbn_client.get(path)

    assert response.status_code == 404
    assert f"{path} does not exist." in response.text


def test_a_redirect_skips_the_user_lookup(isbn_client, monkeypatch):
    loads = []
    monkeypatch.setattr("openlibrary.fastapi.shared.site_page.load_shell_user", lambda: loads.append(1))

    response = isbn_client.get("/isbn/9780306406157", headers={"x-user": "bob"}, follow_redirects=False)

    assert response.status_code == 302
    assert loads == []


def test_a_short_segment_offers_the_create_link_to_an_admin(isbn_client, monkeypatch):
    admin = ShellUser(
        key="/people/admin",
        displayname="admin",
        created=None,
        ia_id=None,
        is_librarian=True,
        is_super_librarian=True,
        open_merges_count=0,
    )
    monkeypatch.setattr("openlibrary.fastapi.shared.site_page.load_shell_user", lambda: admin)

    response = isbn_client.get("/isbn/123", headers={"x-user": "admin"})

    assert response.status_code == 404
    assert "Create it?" in response.text


def test_an_unknown_isbn_hides_the_create_link_from_an_admin(isbn_client, monkeypatch):
    admin = ShellUser(
        key="/people/admin",
        displayname="admin",
        created=None,
        ia_id=None,
        is_librarian=True,
        is_super_librarian=True,
        open_merges_count=0,
    )
    monkeypatch.setattr("openlibrary.fastapi.shared.site_page.load_shell_user", lambda: admin)
    monkeypatch.setattr(fastapi_isbn.Edition, "from_isbn", lambda **kwargs: None)

    response = isbn_client.get("/isbn/9780306406157", headers={"x-user": "admin"})

    assert response.status_code == 404
    assert "Create it?" not in response.text


def test_notfound_escapes_page_keys(isbn_client, monkeypatch):
    pages = [SimpleNamespace(key="/<script>alert(1)</script>", type=SimpleNamespace(key="/type/page"))]
    monkeypatch.setattr(fastapi_isbn, "_page_list", lambda path: pages)
    monkeypatch.setattr(fastapi_isbn.Edition, "from_isbn", lambda **kwargs: None)

    response = isbn_client.get("/isbn/9780306406157/templates")

    assert response.status_code == 404
    assert "<script>alert(1)</script>" not in response.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text


def test_a_lookup_error_keeps_the_webpy_response(isbn_client, monkeypatch):
    def raise_error(**kwargs):
        raise ValueError("boom")

    monkeypatch.setattr(fastapi_isbn.Edition, "from_isbn", raise_error)

    response = isbn_client.get("/isbn/9780306406157")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.text == "ValueError('boom')"
