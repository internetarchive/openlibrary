"""`/admin` on FastAPI: the admin root redirect."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from fastapi.testclient import TestClient

from openlibrary.fastapi.admin import pages

if TYPE_CHECKING:
    from fastapi import FastAPI


def test_admin_redirects_visitors_to_stats(site_page_app: Callable[..., FastAPI]):
    response = TestClient(site_page_app(pages), follow_redirects=False).get("/admin")

    assert response.status_code == 303
    assert response.headers["location"] == "/stats"
