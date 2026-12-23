"""The old ``/account/waitlist`` page, which now sends members to their loans."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openlibrary.fastapi.account import pages

if TYPE_CHECKING:
    from fastapi import FastAPI


@pytest.fixture
def client(site_page_app: Callable[..., FastAPI]) -> TestClient:
    return TestClient(site_page_app(pages), follow_redirects=False)


@pytest.mark.parametrize("user", [None, "testuser"])
def test_waitlist_redirects_to_loans(client: TestClient, user: str | None):
    headers = {"x-user": user} if user else {}
    response = client.get("/account/waitlist", headers=headers)
    assert response.status_code == 303
    assert response.headers["location"] == "/account/loans"
