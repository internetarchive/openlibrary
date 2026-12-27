"""GET and POST /books/add on FastAPI."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import web
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from openlibrary import accounts
from openlibrary.core.jinja import get_jinja_env
from openlibrary.fastapi import addbook as page
from openlibrary.plugins.upstream import addbook as legacy_addbook
from openlibrary.utils.request_context import RequestContextVars, rendered_keys, req_context, site

URL = "/books/add"


def mock_user(*, admin: bool = False, librarian: bool = False):
    class MockUser:
        key = "/people/tester"
        displayname = "Tester"
        created = None

        def is_admin(self) -> bool:
            return admin

        def is_librarian(self) -> bool:
            return librarian or admin

        def can_edit_ocaid(self) -> bool:
            return admin

        def is_librarian_or_higher(self) -> bool:
            return librarian or admin

        def is_super_librarian_or_higher(self) -> bool:
            return admin

    return MockUser()


@pytest.fixture
def client(mock_site, monkeypatch):
    monkeypatch.setitem(get_jinja_env().globals, "static_url", lambda p: f"/static/{p}")
    monkeypatch.setattr("openlibrary.plugins.upstream.code.static_url", lambda p: f"/static/{p}")
    monkeypatch.setitem(get_jinja_env().globals, "icon", lambda *a, **kw: "")
    monkeypatch.setattr("openlibrary.core.shell.user.get_internet_archive_id", lambda key: "@ia")
    monkeypatch.setattr("openlibrary.fastapi.shared.site_page.load_shell_user", lambda: None)
    monkeypatch.setattr(mock_site, "can_write", lambda key: True, raising=False)
    monkeypatch.setattr(mock_site, "_conn", SimpleNamespace(get_auth_token=lambda: None), raising=False)
    monkeypatch.setattr(page, "get_recaptcha", lambda: None)
    monkeypatch.setattr(page, "is_spam", lambda i: False)
    monkeypatch.setattr(accounts, "get_current_user", mock_user)

    app = FastAPI()

    @app.middleware("http")
    async def set_context(request: Request, call_next):
        site.set(mock_site)
        rendered_keys.set(set())
        req_context.set(RequestContextVars(None, "test", "en", True, False, is_bot=False, sfw=False))
        return await call_next(request)

    app.include_router(page.pages)
    return TestClient(app)


def _post_form(**overrides):
    data = {"book_title": "New book", "publisher": "Publisher", "publish_date": "2020"}
    data.update(overrides)
    return data


def _no_matches(monkeypatch):
    solr = Mock()
    solr.select.return_value = Mock(num_found=0, docs=[])
    monkeypatch.setattr(legacy_addbook, "get_solr", lambda: solr)
    return solr


def test_get_renders_the_add_book_form(client):
    response = client.get(URL)

    assert response.status_code == 200
    html = response.text
    assert "<title>Add a book | Open Library</title>" in html
    assert 'id="addbook"' in html
    assert 'name="book_title"' in html
    assert 'name="publisher"' in html
    assert 'name="publish_date"' in html
    assert 'name="id_name"' in html
    assert 'name="web_book_url"' not in html
    assert '<option value="ocaid">' not in html
    assert "multi-input-autocomplete--author" in html
    assert "Please satisfy the reCAPTCHA" not in html


def test_get_shows_ocaid_and_book_url_to_admins_and_the_recaptcha(client, monkeypatch):
    monkeypatch.setattr(accounts, "get_current_user", lambda: mock_user(admin=True))
    recap = web.storage(public_key="pk", script_url="https://captcha.example/api.js")
    monkeypatch.setattr(page, "get_recaptcha", lambda: recap)

    response = client.get(URL)

    html = response.text
    assert '<option value="ocaid">' in html
    assert 'name="web_book_url"' in html
    assert 'data-sitekey="pk"' in html
    assert 'src="https://captcha.example/api.js"' in html


def test_get_shows_the_not_logged_in_notice_to_visitors(client, monkeypatch):
    monkeypatch.setattr(accounts, "get_current_user", lambda: None)

    response = client.get(URL)

    assert response.status_code == 200
    assert 'id="noLogin"' in response.text


def test_get_without_write_access_redirects_to_login(client, monkeypatch):
    monkeypatch.setattr(page, "_can_write", lambda: False)

    response = client.get(URL, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/account/login?redirect=/books/add"


def test_get_prefills_the_author_and_work(client, mock_site):
    mock_site.save({"key": "/authors/OL1A", "type": {"key": "/type/author"}, "name": "Known Author"})
    mock_site.save({"key": "/works/OL1W", "type": {"key": "/type/work"}, "title": "Existing Work"})

    author_response = client.get(URL, params={"author": "/authors/OL1A"})
    assert 'value="Known Author"' in author_response.text

    work_response = client.get(URL, params={"work": "/works/OL1W"})
    assert 'value="Existing Work"' in work_response.text
    assert "readonly" in work_response.text


def test_post_creates_an_author_work_and_edition(client, mock_site, monkeypatch):
    _no_matches(monkeypatch)
    response = client.post(
        URL,
        data=_post_form(**{"authors--0--author--key": "__new__", "author_names--0": "New author"}),
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("/edit?mode=add-work")
    assert mock_site.get("/authors/OL1A").name == "New author"
    work = mock_site.get("/works/OL1W")
    edition = mock_site.get("/books/OL1M")
    assert work.title == edition.title == "New book"
    assert work.authors[0].author.key == "/authors/OL1A"
    assert edition.works[0].key == work.key
    assert mock_site.changesets[-1]["kind"] == "add-book"
    assert mock_site.changesets[-1]["comment"] == "Added new book."


@pytest.mark.parametrize(
    "author_fields",
    [
        {"authors--0--author--key": "", "author_names--0": ""},
        {"authors--0--author--key": "  ", "author_names--0": ""},
        {},
    ],
)
def test_post_without_an_author_saves_a_work_without_authors(client, mock_site, monkeypatch, author_fields):
    solr = _no_matches(monkeypatch)
    response = client.post(URL, data=_post_form(publisher="Test Press", **author_fields), follow_redirects=False)

    assert response.status_code == 303
    work = mock_site.docs["/works/OL1W"]
    assert work["title"] == "New book"
    assert "authors" not in work
    assert len(solr.select.call_args_list) == 2
    assert solr.select.call_args_list[-1].args[0] == {"title": "New book", "author_key": ""}


def test_post_keeps_a_picked_author(client, mock_site, monkeypatch):
    _no_matches(monkeypatch)
    mock_site.save_many([{"type": {"key": "/type/author"}, "key": "/authors/OL9A", "name": "Known author"}])

    response = client.post(
        URL,
        data=_post_form(**{"authors--0--author--key": "/authors/OL9A", "author_names--0": "Known author"}),
        follow_redirects=False,
    )

    assert response.status_code == 303
    work = mock_site.docs["/works/OL1W"]
    assert [author["author"]["key"] for author in work["authors"]] == ["/authors/OL9A"]


def test_post_drops_a_blank_author_row(client, mock_site, monkeypatch):
    _no_matches(monkeypatch)
    mock_site.save_many([{"type": {"key": "/type/author"}, "key": "/authors/OL9A", "name": "Known author"}])
    data = _post_form(
        **{
            "authors--0--author--key": "/authors/OL9A",
            "author_names--0": "Known author",
            "authors--1--author--key": "",
            "author_names--1": "",
            "authors--2--author--key": "__new__",
            "author_names--2": "New author",
        }
    )

    response = client.post(URL, data=data, follow_redirects=False)

    assert response.status_code == 303
    authors = mock_site.docs["/works/OL1W"]["authors"]
    assert [author["author"]["key"] for author in authors] == ["/authors/OL9A", "/authors/OL1A"]
    assert mock_site.get("/authors/OL1A").name == "New author"


def test_post_accepts_a_repost_from_the_check_page_without_authors(client, mock_site, monkeypatch):
    _no_matches(monkeypatch)

    response = client.post(URL, data=_post_form(work="none-of-these"), follow_redirects=False)

    assert response.status_code == 303
    assert "authors" not in mock_site.docs["/works/OL1W"]


def test_post_redirects_to_a_matched_edition(client, mock_site, monkeypatch):
    mock_site.save(
        {
            "key": "/books/OL5M",
            "type": {"key": "/type/edition"},
            "title": "Existing edition",
            "works": [{"key": "/works/OL5W"}],
        }
    )
    mock_site.save({"key": "/works/OL5W", "type": {"key": "/type/work"}, "title": "Existing work"})
    edition = mock_site.get("/books/OL5M")
    monkeypatch.setattr(page, "find_matches", lambda i: edition)

    response = client.post(URL, data=_post_form(), follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].endswith("/edit?mode=found")


def test_post_lists_multiple_matches(client, mock_site, monkeypatch):
    works = [
        web.storage(
            key="/works/OL1W",
            title="Moby Dick",
            cover_url="",
            authors=[SimpleNamespace(name="Herman Melville")],
            edition_count=2,
            first_publish_year=1851,
        ),
        web.storage(key="/works/OL2W", title="Moby-Dick", cover_url="", authors=[], edition_count=1, first_publish_year=None),
    ]
    solr = Mock()
    solr.select.return_value = Mock(num_found=2, docs=works)
    monkeypatch.setattr(legacy_addbook, "get_solr", lambda: solr)

    response = client.post(URL, data=_post_form(**{"authors--0--author--key": "", "author_names--0": ""}))

    assert response.status_code == 200
    html = response.text
    assert "Add a Book" in html
    assert "Moby-Dick" in html
    assert 'id="searchResults"' in html
    assert 'name="work" value="none-of-these"' in html
    assert not [line for line in html.splitlines() if 'name="authors--' in line]


def test_post_match_page_gets_its_own_captcha(client, monkeypatch):
    recap = Mock(public_key="pk", script_url="https://captcha.example/api.js", validate_response=Mock(return_value=True))
    monkeypatch.setattr(page, "get_recaptcha", lambda: recap)
    matches = [web.storage(key="/works/OL1W", title="Moby Dick", cover_url="", authors=[], edition_count=1, first_publish_year=None)]
    monkeypatch.setattr(page, "find_matches", lambda i: matches)

    response = client.post(URL, data=_post_form())

    assert response.status_code == 200
    assert 'data-sitekey="pk"' in response.text
    assert 'id="recaptcha-needed"' in response.text
    assert "One moment... It looks like we already have" in response.text


def test_post_test_mode_reports_a_match_and_no_match(client, monkeypatch):
    monkeypatch.setattr(page, "find_matches", lambda i: web.storage(key="/works/OL1W"))
    matched = client.post(URL, data=_post_form(_test="true"))
    assert matched.status_code == 200
    assert matched.text == 'Matched <a href="/works/OL1W">/works/OL1W</a>'

    monkeypatch.setattr(page, "find_matches", lambda i: None)
    unmatched = client.post(URL, data=_post_form(_test="true"))
    assert unmatched.text == "No match found"


def test_post_with_an_ocaid_copies_the_scan_cover(client, mock_site, monkeypatch):
    _no_matches(monkeypatch)
    monkeypatch.setattr(accounts, "get_current_user", lambda: mock_user(admin=True))
    copied = []
    monkeypatch.setattr(legacy_addbook, "copy_scan_cover", lambda edition, **kwargs: copied.append((edition.key, edition.ocaid)))

    response = client.post(
        URL,
        data=_post_form(id_name="ocaid", id_value="newbook0000auth"),
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert copied == [("/books/OL1M", "newbook0000auth")]


def test_post_with_an_ocaid_that_matches_a_work_copies_the_scan_cover(client, mock_site, monkeypatch):
    mock_site.save_many(
        [
            {"type": {"key": "/type/author"}, "key": "/authors/OL9A", "name": "Author"},
            {"type": {"key": "/type/work"}, "key": "/works/OL5W", "title": "New book"},
        ]
    )
    monkeypatch.setattr(accounts, "get_current_user", lambda: mock_user(admin=True))
    monkeypatch.setattr(page, "find_matches", lambda i: mock_site.get("/works/OL5W"))
    copied = []
    monkeypatch.setattr(legacy_addbook, "copy_scan_cover", lambda edition, **kwargs: copied.append((edition.key, edition.ocaid)))

    response = client.post(
        URL,
        data=_post_form(
            **{
                "authors--0--author--key": "/authors/OL9A",
                "author_names--0": "Author",
                "id_name": "ocaid",
                "id_value": "newbook0000auth",
            }
        ),
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("/edit?mode=add-book")
    assert copied == [("/books/OL1M", "newbook0000auth")]


def test_post_rejects_spam(client, monkeypatch):
    monkeypatch.setattr(page, "is_spam", lambda i: True)

    response = client.post(URL, data=_post_form())

    assert response.status_code == 200
    assert "Oops" in response.text
    assert "Something went wrong. Please try again later." in response.text


def test_post_rejects_an_invalid_book_url_before_spending_the_captcha(client, monkeypatch):
    recap = Mock(public_key="pk", validate_response=Mock(return_value=True))
    monkeypatch.setattr(page, "get_recaptcha", lambda: recap)
    monkeypatch.setattr(page, "is_valid_web_book_url", lambda url: False)

    response = client.post(URL, data=_post_form(web_book_url="javascript:alert(1)"))

    assert response.status_code == 200
    assert "Invalid Book URL" in response.text
    recap.validate_response.assert_not_called()


def test_post_rejects_ocaid_for_non_admin(client):
    response = client.post(URL, data=_post_form(id_name="ocaid", id_value="newitem00arch"))

    assert response.status_code == 200
    assert "You are not allowed to add an Internet Archive ID." in response.text


def test_post_allows_ocaid_for_admin(client, monkeypatch):
    _no_matches(monkeypatch)
    monkeypatch.setattr(accounts, "get_current_user", lambda: mock_user(admin=True))
    monkeypatch.setattr(legacy_addbook, "copy_scan_cover", lambda edition, **kwargs: None)

    response = client.post(URL, data=_post_form(id_name="ocaid", id_value="newitem00arch"), follow_redirects=False)

    assert response.status_code == 303


def test_post_rejects_book_url_for_non_librarian(client, monkeypatch):
    recap = Mock(public_key="pk", validate_response=Mock(return_value=True))
    monkeypatch.setattr(page, "get_recaptcha", lambda: recap)

    response = client.post(URL, data=_post_form(web_book_url="https://coupons.example"))

    assert response.status_code == 200
    assert "You are not allowed to add a Book URL." in response.text
    recap.validate_response.assert_not_called()


def test_post_allows_book_url_for_librarian(client, mock_site, monkeypatch):
    _no_matches(monkeypatch)
    monkeypatch.setattr(accounts, "get_current_user", lambda: mock_user(librarian=True))

    response = client.post(URL, data=_post_form(web_book_url="https://example.org/book"), follow_redirects=False)

    assert response.status_code == 303
    assert mock_site.docs["/books/OL1M"]["providers"] == [{"url": "https://example.org/book", "format": "web"}]


def test_post_checks_captcha_and_fails_closed(client, mock_site, monkeypatch):
    _no_matches(monkeypatch)
    recap = Mock(public_key="pk", validate_response=Mock(return_value=False))
    monkeypatch.setattr(page, "get_recaptcha", lambda: recap)

    response = client.post(URL, data=_post_form(**{"g-recaptcha-response": "token"}))

    assert response.status_code == 200
    assert "Recaptcha solution was incorrect" in response.text
    recap.validate_response.assert_called_once_with("token", "127.0.0.1", fail_open=False)


def test_post_accepts_a_solved_captcha(client, mock_site, monkeypatch):
    _no_matches(monkeypatch)
    recap = Mock(public_key="pk", validate_response=Mock(return_value=True))
    monkeypatch.setattr(page, "get_recaptcha", lambda: recap)

    response = client.post(URL, data=_post_form(**{"g-recaptcha-response": "token"}), follow_redirects=False)

    assert response.status_code == 303
    recap.validate_response.assert_called_once_with("token", "127.0.0.1", fail_open=False)


def test_post_skips_the_captcha_for_exempt_users(client, mock_site, monkeypatch):
    _no_matches(monkeypatch)

    response = client.post(URL, data=_post_form(), follow_redirects=False)

    assert response.status_code == 303
