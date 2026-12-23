"""Tests for the human verification challenge page (/verify_human).

The page is on the ``pages`` router in ``openlibrary/fastapi/account.py``,
and its POST, which returns JSON, on ``router``. Which ``next`` values are safe is tested in
``test_is_safe_redirect``; here we only check that the page uses it.
"""

from __future__ import annotations

from collections.abc import Callable
from http.cookies import SimpleCookie
from typing import TYPE_CHECKING

import pytest
import web
from fastapi import FastAPI
from fastapi.testclient import TestClient

from infogami import config
from openlibrary.accounts.model import check_human_cookies
from openlibrary.fastapi.account import pages, router

if TYPE_CHECKING:
    from fastapi import FastAPI


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI]) -> TestClient:
    return TestClient(site_page_app(pages, router))


def test_renders_with_same_origin_next(client: TestClient, webpy_leftovers: str):
    """Isolation: the page shows only its own request's ``next``, never web.py leftovers."""
    response = client.get("/verify_human", params={"next": "/search?q=x"})
    assert response.status_code == 200
    assert 'data-next="/search?q=x"' in response.text
    assert webpy_leftovers not in response.text


def test_next_outside_site_falls_back_to_home(client: TestClient):
    response = client.get("/verify_human", params={"next": "/\\evil.example"})
    assert 'data-next="/"' in response.text


@pytest.mark.parametrize("cookie", [None, "vf=garbage"])
def test_post_sets_signed_vf_cookie(client: TestClient, monkeypatch: pytest.MonkeyPatch, cookie: str | None):
    """The cookie verifies, and a forged ``vf`` gets a fresh one instead of a 403."""
    # site_page_app has no infobase; get_secret_key() reads this.
    monkeypatch.setattr(config, "infobase", web.storage(secret_key="test-secret-key"), raising=False)

    response = client.post("/verify_human", headers={"Cookie": cookie} if cookie else {})
    assert response.json() == {"success": True}

    set_cookie = response.headers["set-cookie"]
    for attribute in ("HttpOnly", "Max-Age=2592000", "Path=/", "SameSite=lax"):
        assert attribute in set_cookie
    # Parse the header: response.cookies keeps the quoted, \054-escaped value.
    morsel = SimpleCookie()
    morsel.load(set_cookie)
    assert check_human_cookies({"vf": morsel["vf"].value}).verified
