"""`GET /account/login`: the login form page."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from openlibrary.core.env import get_ol_env
from openlibrary.core.shell.user import ShellUser
from openlibrary.fastapi.account import pages

if TYPE_CHECKING:
    from fastapi import FastAPI

URL = "/account/login"


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI]) -> TestClient:
    return TestClient(site_page_app(pages))


def test_the_login_form_has_email_password_and_hidden_fields(client: TestClient):
    response = client.get(URL)

    assert response.status_code == 200
    html = response.text
    assert "<title>Log In | Open Library</title>" in html
    assert 'id="register"' in html
    assert 'name="username"' in html
    assert 'name="password"' in html
    assert 'name="remember"' in html
    assert 'name="redirect"' in html
    assert 'name="action"' in html
    assert '<ol-otp-login redirect="/account/books"></ol-otp-login>' in html
    assert 'id="ia-third-party-logins"' in html
    assert "https://archive.org/account/login.thirdparty.php?origin=https%3A%2F%2Ftestserver" in html


def test_query_params_fill_the_form_and_otp_dialog(client: TestClient):
    response = client.get(URL, params={"username": "patron@example.org", "redirect": "/works/OL1W", "action": "follow:alice"})

    html = response.text
    assert 'value="patron@example.org"' in html
    assert 'value="/works/OL1W"' in html
    assert 'value="follow:alice"' in html
    assert '<ol-otp-login redirect="/works/OL1W"></ol-otp-login>' in html


def test_same_host_referer_is_the_default_redirect(client: TestClient):
    response = client.get(URL, headers={"referer": "https://testserver/books/OL1M"})

    assert 'value="https://testserver/books/OL1M"' in response.text


def test_offsite_referer_is_not_the_default_redirect(client: TestClient):
    response = client.get(URL, headers={"referer": "https://evil.example/books/OL1M"})

    assert 'value="https://evil.example/books/OL1M"' not in response.text


def test_the_third_party_link_honors_dev_host(client: TestClient):
    response = client.get(URL, params={"dev_host": "www-user"})

    assert "https://www-user.archive.org/account/login.thirdparty.php" in response.text


def test_a_logged_in_patron_is_told_so_instead_of_seeing_the_form(client: TestClient):
    response = client.get(URL, headers={"x-user": "alice"})

    html = response.text
    assert 'You are already logged into Open Library as <a href="/people/alice">alice</a>.' in html
    assert 'id="register"' not in html
    assert 'id="ia-third-party-logins"' not in html


def test_a_logged_in_patron_displayname_is_escaped(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "openlibrary.fastapi.shared.site_page.load_shell_user",
        lambda: ShellUser(
            key="/people/alice",
            displayname="<script>alert(1)</script>",
            created=None,
            ia_id=None,
            is_librarian=False,
            is_super_librarian=False,
            open_merges_count=0,
        ),
    )
    response = client.get(URL, headers={"x-user": "alice"})

    assert "<script>alert(1)</script>" not in response.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text


def test_dev_credentials_are_shown_only_in_local_dev_to_anonymous_visitors(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(get_ol_env(), "LOCAL_DEV", True)

    anonymous = client.get(URL)
    logged_in = client.get(URL, headers={"x-user": "alice"})

    assert 'id="autofill-dev-credentials"' in anonymous.text
    assert 'id="autofill-dev-credentials"' not in logged_in.text


def test_the_form_escapes_the_username_query_param(client: TestClient):
    response = client.get(URL, params={"username": '"><script>alert(1)</script>'})

    assert "<script>alert(1)</script>" not in response.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text


def test_get_matches_head_status(client: TestClient):
    response = client.head(URL)

    assert response.status_code == 200
