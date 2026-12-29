"""`/account/privacy` on FastAPI: the privacy and content moderation settings page."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import TYPE_CHECKING
from urllib.parse import unquote

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from openlibrary.fastapi import account as fastapi_account
from openlibrary.fastapi.account import pages

if TYPE_CHECKING:
    from fastapi import FastAPI


class FakeUser:
    def __init__(self, prefs: dict | None = None, safe_mode: str = "no"):
        self.key = "/people/alice"
        self.displayname = "Alice"
        self.prefs = prefs or {"public_readlog": "no", "safe_mode": "no"}
        self.safe_mode = safe_mode
        self.saved: list[dict] = []

    def preferences(self) -> dict:
        return dict(self.prefs)

    def save_preferences(self, prefs: dict) -> None:
        self.saved.append(dict(prefs))
        self.prefs.update(prefs)

    def get_safe_mode(self) -> str:
        return self.safe_mode


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI]) -> TestClient:
    return TestClient(site_page_app(pages), follow_redirects=False)


@pytest.fixture
def user(monkeypatch: pytest.MonkeyPatch) -> FakeUser:
    fake = FakeUser()
    monkeypatch.setattr(fastapi_account.accounts, "get_current_user", lambda: fake)
    return fake


def _cookie_headers(response) -> dict[str, str]:
    cookies = {}
    for header in response.headers.get_list("set-cookie"):
        name, value = header.split(";", 1)[0].split("=", 1)
        cookies[name] = value
    return cookies


def _radio(soup: BeautifulSoup, name: str, value: str):
    radio = soup.select_one(f'input[name="{name}"][value="{value}"]')
    assert radio is not None
    return radio


def test_a_visitor_is_sent_to_login(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(fastapi_account.accounts, "get_current_user", lambda: None)

    response = client.get("/account/privacy")

    assert response.status_code == 303
    assert response.headers["location"] == "/account/login?redirect=%2Faccount%2Fprivacy"


def test_a_visitor_post_is_sent_to_login(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(fastapi_account.accounts, "get_current_user", lambda: None)

    response = client.post("/account/privacy", data={"public_readlog": "yes", "safe_mode": "yes"})

    assert response.status_code == 303
    assert response.headers["location"] == "/account/login?redirect=%2Faccount%2Fprivacy"


def test_privacy_page_shows_the_current_settings(client: TestClient, user: FakeUser):
    user.prefs = {"public_readlog": "yes", "safe_mode": "no"}

    response = client.get("/account/privacy", headers={"x-user": "alice"})

    assert response.status_code == 200
    html = response.text
    assert "<title>Your Privacy on Open Library | Open Library</title>" in html
    assert '<a href="/account/books">Reading Log</a>' in html
    assert '<a href="/people/alice">Alice</a>' in html
    soup = BeautifulSoup(html, "lxml")
    assert _radio(soup, "public_readlog", "yes").get("checked") is not None
    assert _radio(soup, "public_readlog", "no").get("checked") is None
    assert _radio(soup, "safe_mode", "no").get("checked") is not None


def test_saving_settings_updates_preferences_and_shows_a_flash(client: TestClient, user: FakeUser, monkeypatch: pytest.MonkeyPatch):
    safe_changes = []
    toggles = []
    monkeypatch.setattr(fastapi_account.app_metrics, "safe_mode_change", safe_changes.append)
    monkeypatch.setattr(fastapi_account.PubSub, "toggle_privacy_sync", lambda publisher, private=True: toggles.append((publisher, private)))

    response = client.post("/account/privacy", data={"public_readlog": "no", "safe_mode": "yes"}, headers={"x-user": "alice"})

    assert response.status_code == 303
    assert response.headers["location"] == "/account"
    assert user.saved == [{"public_readlog": "no", "safe_mode": "yes"}]
    assert safe_changes == ["on"]
    assert toggles == [("alice", True)]
    cookies = _cookie_headers(response)
    assert cookies["sfw"] == "yes"
    assert json.loads(unquote(cookies["flash"])) == [{"type": "note", "message": "Notification preferences have been updated successfully."}]


def test_making_the_reading_log_public_and_turning_safe_mode_off(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    fake = FakeUser(safe_mode="yes")
    monkeypatch.setattr(fastapi_account.accounts, "get_current_user", lambda: fake)
    safe_changes = []
    toggles = []
    monkeypatch.setattr(fastapi_account.app_metrics, "safe_mode_change", safe_changes.append)
    monkeypatch.setattr(fastapi_account.PubSub, "toggle_privacy_sync", lambda publisher, private=True: toggles.append((publisher, private)))

    response = client.post("/account/privacy", data={"public_readlog": "yes", "safe_mode": "no"}, headers={"x-user": "alice"})

    assert response.status_code == 303
    assert safe_changes == ["off"]
    assert toggles == [("alice", False)]
    cookies = _cookie_headers(response)
    assert cookies.get("sfw") in (None, "", '""')
