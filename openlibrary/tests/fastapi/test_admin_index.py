"""`/admin` on FastAPI: the admin root redirect."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from openlibrary.fastapi.admin import pages

if TYPE_CHECKING:
    from fastapi import FastAPI


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI]) -> TestClient:
    return TestClient(site_page_app(pages), follow_redirects=False)


def test_admin_redirects_to_stats(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("openlibrary.fastapi.auth.get_current_user", lambda: SimpleNamespace(is_admin=lambda: True))

    response = client.get("/admin")

    assert response.status_code == 303
    assert response.headers["location"] == "/stats"


@pytest.mark.parametrize("user", [None, SimpleNamespace(is_admin=lambda: False)])
def test_admin_requires_the_admin_group(client: TestClient, monkeypatch: pytest.MonkeyPatch, user):
    monkeypatch.setattr("openlibrary.fastapi.auth.get_current_user", lambda: user)

    response = client.get("/admin")

    assert response.status_code == 403
