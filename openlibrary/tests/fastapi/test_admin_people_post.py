"""`POST /admin/people/{username}` on FastAPI: the admin person page's account actions.

The GET page still renders through web.py; these test the actions the form posts.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import unquote

import pytest
import web
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from openlibrary.fastapi import admin as fastapi_admin
from openlibrary.fastapi.admin import router
from openlibrary.fastapi.auth import require_admin
from openlibrary.fastapi.shared.dependencies import get_client_ip

URL = "/admin/people/alice"
CLIENT_IP = "203.0.113.7"


@pytest.fixture
def account(monkeypatch: pytest.MonkeyPatch):
    mock = MagicMock()
    mock.get_user.return_value = SimpleNamespace(key="/people/alice")
    monkeypatch.setattr(fastapi_admin.accounts, "find", lambda **kwargs: mock)
    return mock


@pytest.fixture(autouse=True)
def _email_is_available(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(fastapi_admin.email_not_already_used, "valid", lambda email: True)


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI]) -> TestClient:
    app = site_page_app(router)
    app.dependency_overrides[require_admin] = lambda: None
    app.dependency_overrides[get_client_ip] = lambda: CLIENT_IP
    return TestClient(app)


def _flash(response):
    for header in response.headers.get_list("set-cookie"):
        if header.startswith("flash="):
            raw = header.split(";", 1)[0].split("=", 1)[1]
            return json.loads(unquote(raw))
    return None


def test_update_email(client: TestClient, account):
    response = client.post(URL, follow_redirects=False, data={"action": "update_email", "email": "new@example.org"})

    assert response.status_code == 303
    assert response.headers["Location"] == URL
    account.update_email.assert_called_once_with("new@example.org")
    assert _flash(response) == [{"type": "info", "message": "Email updated successfully!"}]


def test_an_invalid_email_returns_to_the_page_with_its_message(client: TestClient, account):
    response = client.post(URL, follow_redirects=False, data={"action": "update_email", "email": "not-an-email"})

    assert response.status_code == 303
    assert _flash(response) == [{"type": "error", "message": "Must be a valid email address"}]
    account.update_email.assert_not_called()


def test_an_email_already_used_returns_to_the_page_with_its_message(client: TestClient, account, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(fastapi_admin.email_not_already_used, "valid", lambda email: False)

    response = client.post(URL, follow_redirects=False, data={"action": "update_email", "email": "used@example.org"})

    assert response.status_code == 303
    assert _flash(response) == [{"type": "error", "message": "Email already registered"}]
    account.update_email.assert_not_called()


def test_update_password(client: TestClient, account):
    response = client.post(URL, follow_redirects=False, data={"action": "update_password", "password": "new-password"})

    assert response.status_code == 303
    account.update_password.assert_called_once_with("new-password")
    assert _flash(response) == [{"type": "info", "message": "Password updated successfully!"}]


def test_an_invalid_password_returns_to_the_page_with_its_message(client: TestClient, account):
    response = client.post(URL, follow_redirects=False, data={"action": "update_password", "password": "x"})

    assert response.status_code == 303
    assert _flash(response) == [{"type": "error", "message": "Must be between 3 and 20 characters"}]
    account.update_password.assert_not_called()


def test_activate_account(client: TestClient, account):
    response = client.post(URL, follow_redirects=False, data={"action": "activate_account"})

    assert response.status_code == 303
    account.activate.assert_called_once()


def test_block_account(client: TestClient, account):
    response = client.post(URL, follow_redirects=False, data={"action": "block_account"})

    assert response.status_code == 303
    account.block.assert_called_once()


def test_block_account_and_revert(client: TestClient, account, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(fastapi_admin, "revert_all_user_edits", lambda account: (3, 2))

    response = client.post(URL, follow_redirects=False, data={"action": "block_account_and_revert"})

    assert response.status_code == 303
    account.block.assert_called_once()
    assert _flash(response) == [{"type": "info", "message": "Blocked the account and reverted all 3 edits. 2 records deleted."}]


@pytest.mark.parametrize(
    ("form", "method"),
    [
        ({"action": "update_email", "email": "new@example.org"}, "update_email"),
        ({"action": "update_password", "password": "new-password"}, "update_password"),
        ({"action": "activate_account"}, "activate"),
        ({"action": "block_account"}, "block"),
        ({"action": "unblock_account"}, "unblock"),
        ({"action": "add_tag", "tag": "spammer"}, "add_tag"),
        ({"action": "remove_tag", "tag": "spammer"}, "remove_tag"),
        ({"action": "set_bot_flag", "bot": "true"}, "set_bot_flag"),
        ({"action": "anonymize_account"}, "anonymize_sync"),
    ],
)
def test_account_writes_run_with_the_client_ip(client: TestClient, account, form: dict[str, str], method: str):
    """Infobase reads web.ctx.ip when it logs a write, and raises if it is missing."""
    seen = []

    def record_ip(*args, **kwargs):
        seen.append(web.ctx.get("ip"))
        return MagicMock()

    getattr(account, method).side_effect = record_ip

    client.post(URL, follow_redirects=False, data=form)

    assert seen == [CLIENT_IP]


def test_block_and_revert_runs_with_the_client_ip(client: TestClient, account, monkeypatch: pytest.MonkeyPatch):
    seen = []
    account.block.side_effect = lambda: seen.append(web.ctx.get("ip"))

    def revert(account):
        seen.append(web.ctx.get("ip"))
        return 3, 2

    monkeypatch.setattr(fastapi_admin, "revert_all_user_edits", revert)

    client.post(URL, follow_redirects=False, data={"action": "block_account_and_revert"})

    assert seen == [CLIENT_IP, CLIENT_IP]


def test_unblock_account(client: TestClient, account):
    response = client.post(URL, follow_redirects=False, data={"action": "unblock_account"})

    assert response.status_code == 303
    account.unblock.assert_called_once()


@pytest.mark.parametrize(("action", "method"), [("add_tag", "add_tag"), ("remove_tag", "remove_tag")])
def test_tags_answer_json(client: TestClient, account, action: str, method: str):
    response = client.post(URL, follow_redirects=False, data={"action": action, "tag": "spammer"})

    assert response.status_code == 200
    assert response.json() == {"ok": "true"}
    getattr(account, method).assert_called_once_with("spammer")


@pytest.mark.parametrize(("bot", "expected"), [("true", True), ("false", False), ("", False)])
def test_set_bot_flag(client: TestClient, account, bot: str, expected: bool):
    client.post(URL, follow_redirects=False, data={"action": "set_bot_flag", "bot": bot})

    account.set_bot_flag.assert_called_once_with(expected)


def test_su_is_forbidden(client: TestClient, account):
    response = client.post(URL, follow_redirects=False, data={"action": "su"})

    assert response.status_code == 403


def test_anonymize_account(client: TestClient, account):
    account.anonymize_sync.return_value = {
        "new_username": "anonymous-123",
        "booknotes_count": 1,
        "ratings_count": 2,
        "observations_count": 3,
        "bookshelves_count": 4,
        "merge_request_count": 5,
    }

    response = client.post(URL, follow_redirects=False, data={"action": "anonymize_account"})

    assert response.status_code == 303
    account.anonymize_sync.assert_called_once_with(test=False)
    assert _flash(response) == [
        {
            "type": "info",
            "message": (
                "Account anonymized. New username: anonymous-123. Notes deleted: 1. "
                "Ratings updated: 2. Observations updated: 3. Bookshelves updated: 4. Merge requests updated: 5"
            ),
        }
    ]


def test_a_dry_run_is_passed_to_anonymize(client: TestClient, account):
    account.anonymize_sync.return_value = dict.fromkeys(
        ("new_username", "booknotes_count", "ratings_count", "observations_count", "bookshelves_count", "merge_request_count"),
        0,
    )

    client.post(URL, follow_redirects=False, data={"action": "anonymize_account", "dry_run": "on"})

    account.anonymize_sync.assert_called_once_with(test=True)


def test_an_unknown_action_redirects_to_the_page(client: TestClient, account):
    response = client.post(URL, follow_redirects=False, data={"action": "something_else"})

    assert response.status_code == 303
    assert response.headers["Location"] == URL
    assert _flash(response) is None


def test_an_unknown_account_is_404(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(fastapi_admin.accounts, "find", lambda **kwargs: None)

    response = client.post(URL, follow_redirects=False, data={"action": "block_account"})

    assert response.status_code == 404


def test_require_admin_rejects_non_admins(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("openlibrary.fastapi.auth.get_current_user", lambda: MagicMock(is_admin=lambda: False))
    with pytest.raises(HTTPException) as exc:
        require_admin()

    assert exc.value.status_code == 403


def test_require_admin_allows_admins(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("openlibrary.fastapi.auth.get_current_user", lambda: MagicMock(is_admin=lambda: True))
    assert require_admin() is None
