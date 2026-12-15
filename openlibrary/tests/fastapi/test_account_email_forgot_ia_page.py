"""`/account/email/forgot-ia` on FastAPI: the form.

FastAPI serves the GET only; the form posts to the web.py handler, which does the
lookup. Both render `account/email/forgot-ia.html.jinja`. The shell around the
page is tested in `test_site_page.py`; these test the page's own body.
"""

from types import SimpleNamespace

import pytest
import web
from fastapi.testclient import TestClient

from openlibrary.core.jinja import render_jinja_template
from openlibrary.fastapi.account import pages
from openlibrary.plugins.upstream import account as legacy_account

PAGE = "account/email/forgot-ia.html.jinja"


class FakeAccount:
    """An Open Library account: `password` is its right one, `ia_email` its linked Archive.org one."""

    def __init__(self, password: str, ia_email: str | None = None):
        self.password = password
        self.ia_account = SimpleNamespace(email=ia_email) if ia_email else None

    def get_linked_ia_account(self):
        return self.ia_account


ACCOUNTS = {
    "linked@example.org": FakeAccount("right", "ia@archive.org"),
    "escaped@example.org": FakeAccount("right", "ia<script>@archive.org"),
    "unlinked@example.org": FakeAccount("right"),
}

#: The form to post, the Archive.org email it should show, and the error when it shows none.
LOOKUPS = [
    ({"email": "linked@example.org", "password": "right"}, "ia@archive.org", ""),
    ({"email": "escaped@example.org", "password": "right"}, "ia<script>@archive.org", ""),
    ({"email": "not an email", "password": "right"}, "", "Please enter a valid Open Library email"),
    ({"email": "nobody@example.org", "password": "right"}, "", "Sorry, this Open Library account does not exist"),
    ({"email": "linked@example.org", "password": "wrong"}, "", "Incorrect password"),
    (
        {"email": "unlinked@example.org", "password": "right"},
        "",
        "Open Library Account not linked. Login with your Open Library credentials to connect or create an Archive.org account",
    ),
]


class FakeOpenLibraryAccounts:
    """Stands in for `OpenLibraryAccount`: the two lookups the page makes, and no I/O."""

    @staticmethod
    def get_by_email(email: str) -> FakeAccount | None:
        return ACCOUNTS.get(email)

    @staticmethod
    def authenticate(email: str, password: str) -> str:
        account = ACCOUNTS.get(email)
        return "ok" if account and account.password == password else "account_bad_password"


@pytest.fixture
def accounts(monkeypatch) -> None:
    """The accounts the web.py lookup finds, in place of the store and the Internet Archive."""
    monkeypatch.setattr(legacy_account, "OpenLibraryAccount", FakeOpenLibraryAccounts)


@pytest.fixture
def client(site_page_app) -> TestClient:
    return TestClient(site_page_app(pages))


def test_the_form_asks_for_an_open_library_email_and_password(client):
    response = client.get("/account/email/forgot-ia")

    assert response.status_code == 200
    html = response.text
    assert "<title>Forgot Your Email? | Open Library</title>" in html
    assert 'action="/account/email/forgot-ia"' in html
    assert 'name="email"' in html
    assert 'name="password"' in html
    assert 'href="https://archive.org/forgot-password"' in html
    assert '<div class="note">' not in html  # no error yet


def test_the_lookup_post_belongs_to_webpy(client):
    response = client.post("/account/email/forgot-ia", data={"email": "linked@example.org", "password": "right"})

    assert response.status_code == 405


def test_the_page_does_not_read_webpy_ctx(client, webpy_leftovers):
    """The page renders without web.py's request state, which a FastAPI request must not touch."""
    response = client.get("/account/email/forgot-ia")

    assert response.status_code == 200
    assert webpy_leftovers not in response.text


def test_webpy_get_renders_the_fastapi_body(monkeypatch, request_context_fixture):
    """Until web.py's handler is retired, both servers render the same page body."""
    request_context_fixture(lang="en")

    result = legacy_account.account_ia_email_forgot().GET()

    assert result.title == "Forgot Your Email?"  # web.py's layout reads the title from here
    assert str(result) == render_jinja_template(PAGE, email="", err="")


@pytest.mark.parametrize(("form", "shown", "err"), LOOKUPS)
def test_webpy_post_renders_the_jinja_body(monkeypatch, request_context_fixture, accounts, form, shown, err):
    """web.py's POST renders the Jinja body for the lookup it made.

    ``web.input`` is stubbed: reading the request is the one part the handler does its own way.
    """
    request_context_fixture(lang="en")
    monkeypatch.setattr(web, "input", lambda **defaults: web.storage(defaults | form))

    result = legacy_account.account_ia_email_forgot().POST()

    assert result.title == "Forgot Your Email?"
    assert str(result) == render_jinja_template(PAGE, email=shown, err=err)
