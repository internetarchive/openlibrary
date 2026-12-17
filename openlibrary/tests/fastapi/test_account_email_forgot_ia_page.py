"""`/account/email/forgot-ia` on FastAPI: the form and its lookup.

The GET renders the empty form and the POST re-renders it with the linked
archive.org email or an error. The shell around the page is tested in
`test_site_page.py`; these test the page's own body.
"""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from openlibrary.fastapi import account as fastapi_account
from openlibrary.fastapi.account import pages

URL = "/account/email/forgot-ia"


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

NOT_LINKED = "Open Library Account not linked. Login with your Open Library credentials to connect or create an Archive.org account"

#: The form to post, the Archive.org email it should show, and the error when it shows none.
LOOKUPS = [
    ({"email": "linked@example.org", "password": "right"}, "ia@archive.org", ""),
    ({"email": "not an email", "password": "right"}, "", "Please enter a valid Open Library email"),
    ({"email": "nobody@example.org", "password": "right"}, "", "Sorry, this Open Library account does not exist"),
    ({"email": "linked@example.org", "password": "wrong"}, "", "Incorrect password"),
    ({"email": "unlinked@example.org", "password": "right"}, "", NOT_LINKED),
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
    """The accounts the lookup finds, in place of the store and the Internet Archive."""
    monkeypatch.setattr(fastapi_account, "OpenLibraryAccount", FakeOpenLibraryAccounts)
    monkeypatch.setattr(fastapi_account, "valid_email", lambda email: "@" in email and "." in email.rsplit("@", 1)[-1])


@pytest.fixture
def client(site_page_app) -> TestClient:
    return TestClient(site_page_app(pages))


def test_the_form_asks_for_an_open_library_email_and_password(client):
    response = client.get(URL)

    assert response.status_code == 200
    html = response.text
    assert "<title>Forgot Your Email? | Open Library</title>" in html
    assert 'action="/account/email/forgot-ia"' in html
    assert 'name="email"' in html
    assert 'name="password"' in html
    assert 'href="https://archive.org/forgot-password"' in html
    assert '<div class="note">' not in html  # no error yet


@pytest.mark.parametrize(("form", "shown", "err"), LOOKUPS)
def test_the_lookup_post_shows_the_email_or_the_error(client, accounts, form, shown, err):
    response = client.post(URL, data=form)

    assert response.status_code == 200
    html = response.text
    assert "<title>Forgot Your Email? | Open Library</title>" in html
    if shown:
        assert f"<strong>{shown}</strong>" in html
        assert 'name="password"' not in html  # the answer replaces the form
    else:
        assert f'<div class="note">{err}</div>' in html
        assert 'action="/account/email/forgot-ia"' in html


def test_the_linked_email_is_escaped(client, accounts):
    response = client.post(URL, data={"email": "escaped@example.org", "password": "right"})

    assert "<strong>ia&lt;script&gt;@archive.org</strong>" in response.text
    assert "ia<script>@archive.org" not in response.text


def test_the_query_string_is_the_fallback_for_the_form(client, accounts):
    """web.py's web.input() merged the form with the query string."""
    response = client.post(URL, params={"email": "linked@example.org", "password": "right"})

    assert "<strong>ia@archive.org</strong>" in response.text


def test_the_form_beats_the_query_string(client, accounts):
    response = client.post(
        URL,
        params={"email": "nobody@example.org", "password": "wrong"},
        data={"email": "linked@example.org", "password": "right"},
    )

    assert "<strong>ia@archive.org</strong>" in response.text


def test_the_lookup_does_not_read_webpy_ctx(client, accounts, webpy_leftovers):
    """The page renders without web.py's request state, which a FastAPI request must not touch."""
    response = client.post(URL, data={"email": "linked@example.org", "password": "right"})

    assert response.status_code == 200
    assert webpy_leftovers not in response.text
