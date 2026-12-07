"""The old ``/account/waitlist`` page, which now sends members to their loans."""

import pytest
import web
from fastapi.testclient import TestClient

from openlibrary.fastapi.account import pages
from openlibrary.plugins.upstream.account import account_waitlist


@pytest.fixture
def client(site_page_app) -> TestClient:
    return TestClient(site_page_app(pages), follow_redirects=False)


@pytest.mark.parametrize("user", [None, "testuser"])
def test_waitlist_redirects_to_loans(client, user):
    headers = {"x-user": user} if user else {}
    response = client.get("/account/waitlist", headers=headers)
    assert response.status_code == 303
    assert response.headers["location"] == "/account/loans"


def test_waitlist_answers_head(client):
    response = client.head("/account/waitlist")
    assert response.status_code == 303
    assert response.headers["location"] == "/account/loans"


def test_webpy_handler_sends_the_same_redirect(client, monkeypatch):
    """Until web.py's handler is retired, both servers send members to the same place."""
    monkeypatch.setattr(web.ctx, "home", "", raising=False)
    monkeypatch.setattr(web.ctx, "path", "/account/waitlist", raising=False)
    monkeypatch.setattr(web.ctx, "headers", [], raising=False)
    monkeypatch.setattr(web.ctx, "status", "200 OK", raising=False)
    with pytest.raises(web.seeother):
        account_waitlist().GET()
    assert web.ctx.status == "303 See Other"
    assert dict(web.ctx.headers)["Location"] == client.get("/account/waitlist").headers["location"]
