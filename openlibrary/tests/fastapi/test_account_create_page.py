"""`GET` and `POST /account/create` on FastAPI: the signup form and its submission.

The shell around the page is tested in `test_site_page.py`; these test the form,
its validation, and what the POST does with a valid or refused signup.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import cast
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openlibrary.accounts import OLAuthenticationError
from openlibrary.core.shell.user import ShellUser
from openlibrary.fastapi import account as fastapi_account
from openlibrary.fastapi.account import pages
from openlibrary.fastapi.shared.dependencies import get_client_ip
from openlibrary.plugins.openlibrary.pd import PDOption

URL = "/account/create"


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI]) -> TestClient:
    return TestClient(site_page_app(pages))


@pytest.fixture(autouse=True)
def _page_dependencies(monkeypatch: pytest.MonkeyPatch):
    """Keep the page off the store, archive.org, the PD search, and the real icon hash."""
    monkeypatch.setattr(fastapi_account, "get_pd_options", lambda: [PDOption("BARD", "bard"), PDOption("BookShare", "bookshare")])
    monkeypatch.setattr(fastapi_account, "icon_sprite_url", lambda: "/static/icons/sprite.svg")
    monkeypatch.setattr(fastapi_account, "_recaptcha", lambda: None)
    monkeypatch.setattr(fastapi_account.forms, "find_account", lambda **kwargs: None)
    monkeypatch.setattr(fastapi_account.forms, "find_ia_account", lambda **kwargs: None)
    monkeypatch.setattr(fastapi_account.forms.spamcheck, "is_spam_email", lambda email: False)


@pytest.fixture
def create(monkeypatch: pytest.MonkeyPatch):
    mock = MagicMock()
    monkeypatch.setattr(fastapi_account.InternetArchiveAccount, "create", mock)
    return mock


def _signup(**overrides):
    data = {"email": "new@example.org", "username": "newuser", "password": "secret"}
    data.update(overrides)
    return data


def test_the_form_asks_for_an_email_screen_name_and_password(client: TestClient):
    response = client.get(URL)

    assert response.status_code == 200
    html = response.text
    assert "<title>Sign Up to Open Library | Open Library</title>" in html
    assert 'id="register"' in html
    assert 'id="emailAddr"' in html
    assert 'name="email"' in html
    assert 'name="username"' in html
    assert 'name="password"' in html
    assert 'id="ia_newsletter"' in html
    assert 'id="pd-request"' in html
    assert '<option value="bard" label="BARD"></option>' in html
    assert "data-sitekey" not in html


def test_an_anonymous_visitor_gets_the_third_party_login_link(client: TestClient):
    response = client.get(URL)

    assert 'id="ia-third-party-logins"' in response.text
    assert "https://archive.org/account/login.thirdparty.php?origin=https%3A%2F%2Ftestserver" in response.text


def test_the_third_party_login_link_honors_dev_host(client: TestClient):
    response = client.get(URL, params={"dev_host": "www-user"})

    assert "https://www-user.archive.org/account/login.thirdparty.php" in response.text


def test_a_logged_in_patron_is_told_so_instead_of_seeing_the_form(client: TestClient):
    response = client.get(URL, headers={"x-user": "alice"})

    html = response.text
    assert 'You are already logged into Open Library as <a href="/people/alice">alice</a>.' in html
    assert 'id="register"' not in html
    assert 'id="ia-third-party-logins"' not in html


def test_a_logged_in_patron_shows_the_displayname_from_the_shell_user(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "openlibrary.fastapi.shared.site_page.load_shell_user",
        lambda: ShellUser(
            key="/people/alice",
            displayname="Alice Liddell",
            created=None,
            ia_id=None,
            is_librarian=False,
            is_super_librarian=False,
            open_merges_count=0,
        ),
    )
    monkeypatch.setattr(fastapi_account.accounts, "get_current_user", pytest.fail)

    response = client.get(URL, headers={"x-user": "alice"})

    assert '<a href="/people/alice">Alice Liddell</a>' in response.text


def test_the_form_escapes_a_pd_option_label(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(fastapi_account, "get_pd_options", lambda: [PDOption("<script>alert(1)</script>", "org")])

    response = client.get(URL)

    assert "<script>alert(1)</script>" not in response.text
    assert 'label="&lt;script&gt;alert(1)&lt;/script&gt;"' in response.text


def test_a_valid_signup_creates_the_internet_archive_account(client: TestClient, create):
    response = client.post(URL, data=_signup())

    assert response.status_code == 200
    assert "<title>Verification email sent | Open Library</title>" in response.text
    assert "new@example.org" in response.text
    assert "Hi, newuser!" in response.text
    assert 'id="page-view-events"' in response.text
    create.assert_called_once_with(
        screenname="newuser",
        email="new@example.org",
        password="secret",
        notifications=[],
        verified=False,
        retries=3,
    )


@pytest.mark.parametrize(
    ("error", "outcome"),
    [(None, "ok"), (OLAuthenticationError("username_registered"), "failed")],
)
def test_signups_are_counted_by_outcome(client: TestClient, create, monkeypatch: pytest.MonkeyPatch, error, outcome: str):
    create.side_effect = error
    app_metrics = MagicMock()
    monkeypatch.setattr(fastapi_account, "app_metrics", app_metrics)

    client.post(URL, data=_signup())

    app_metrics.signup.assert_called_once_with(outcome)


def test_the_newsletter_checkbox_subscribes_to_both_lists(client: TestClient, create):
    client.post(URL, data=_signup(ia_newsletter="on"))

    assert create.call_args.kwargs["notifications"] == ["ml_best_of", "ml_updates"]


def test_a_print_disability_request_sets_the_pda_cookie(client: TestClient, create):
    response = client.post(URL, data=_signup(pd_request="on", pd_program="bard"))

    assert any(cookie.startswith("pda=bard") for cookie in response.headers.get_list("set-cookie"))


def test_an_invalid_email_re_renders_the_form_with_its_error(client: TestClient, create):
    response = client.post(URL, data=_signup(email="not-an-email"))

    assert response.status_code == 200
    assert 'id="register"' in response.text
    assert "Must be a valid email address" in response.text
    create.assert_not_called()


def test_missing_fields_re_renders_with_errors_instead_of_500(client: TestClient, create):
    response = client.post(URL, data={})

    assert response.status_code == 200
    html = response.text
    assert "Must be a valid email address" in html
    assert "Must be between 3 and 20 letters and numbers" in html
    assert "Must be between 3 and 20 characters" in html
    create.assert_not_called()


def test_the_archive_org_error_is_shown_on_the_form(client: TestClient, create):
    create.side_effect = OLAuthenticationError("email_registered")

    response = client.post(URL, data=_signup())

    assert response.status_code == 200
    assert 'id="register"' in response.text
    assert "This email is already registered" in response.text


def test_the_verify_page_escapes_the_submitted_email(client: TestClient, create):
    response = client.post(URL, data=_signup(email="x<script>@example.org"))

    assert "<script>@example.org" not in response.text
    assert "x&lt;script&gt;@example.org" in response.text


def test_recaptcha_is_required_when_configured(client: TestClient, create, monkeypatch: pytest.MonkeyPatch):
    # TestClient.app is typed as a bare ASGI app.
    cast(FastAPI, client.app).dependency_overrides[get_client_ip] = lambda: "203.0.113.5"
    recap = MagicMock(public_key="site-key", validate_response=MagicMock(return_value=False))
    monkeypatch.setattr(fastapi_account, "_recaptcha", lambda: recap)

    response = client.post(URL, data=_signup(**{"g-recaptcha-response": "token"}))

    assert response.status_code == 200
    assert 'id="register"' in response.text
    recap.validate_response.assert_called_once_with("token", remoteip="203.0.113.5")
    create.assert_not_called()


def test_recaptcha_shows_its_widget_when_configured(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    recap = MagicMock(public_key="site-key", script_url="https://captcha.example/api.js")
    monkeypatch.setattr(fastapi_account, "_recaptcha", lambda: recap)

    response = client.get(URL)

    html = response.text
    assert "https://captcha.example/api.js" in html
    assert 'data-sitekey="site-key"' in html


def test_a_successful_signup_does_not_leak_webpy_ctx(client: TestClient, create, webpy_leftovers: str):
    response = client.post(URL, data=_signup())

    assert response.status_code == 200
    assert webpy_leftovers not in response.text
    create.assert_called_once()


def test_the_get_does_not_leak_webpy_ctx(client: TestClient, webpy_leftovers: str):
    response = client.get(URL)

    assert response.status_code == 200
    assert webpy_leftovers not in response.text
