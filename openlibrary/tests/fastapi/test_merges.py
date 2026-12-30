"""The /merges community edit request queue on FastAPI."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, cast
from unittest.mock import MagicMock

import pytest
from bs4 import BeautifulSoup
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openlibrary.core.edits import CommunityEditsQueue
from openlibrary.core.shell.user import ShellUser
from openlibrary.fastapi import merges as fastapi_merges
from openlibrary.fastapi.auth import AuthenticatedUser, require_librarian

if TYPE_CHECKING:
    import httpx2


class RoleTestClient(TestClient):
    """A client whose shell-user role a test can switch mid-test (see the client fixture)."""

    as_role: Callable[[str], None]


ROWS = [
    {
        "id": 7,
        "title": "A merge request",
        "mr_type": 1,
        "status": 1,
        "url": "/works/merge?records=OL1W,OL2W",
        "submitter": "alice",
        "reviewer": None,
        "created": dt.datetime(2026, 1, 1),
        "comments": {"comments": [{"username": "alice", "message": "please merge"}]},
    }
]


def shell_user(is_librarian: bool, *, is_super_librarian: bool = False) -> ShellUser:
    return ShellUser(
        key="/people/u",
        displayname="u",
        created=None,
        ia_id=None,
        is_librarian=is_librarian,
        is_super_librarian=is_super_librarian,
        open_merges_count=0,
    )


@pytest.fixture
def merge_queries(monkeypatch):
    get_requests = MagicMock()
    get_requests.return_value.list.return_value = ROWS
    monkeypatch.setattr(CommunityEditsQueue, "get_requests", get_requests)
    counts = MagicMock(side_effect=lambda mode, **kwargs: 30 if mode == "open" else 4)
    monkeypatch.setattr(CommunityEditsQueue, "get_counts_by_mode", counts)
    monkeypatch.setattr(CommunityEditsQueue, "get_submitters", MagicMock(return_value=[{"submitter": "alice"}]))
    monkeypatch.setattr(CommunityEditsQueue, "get_reviewers", MagicMock(return_value=[{"reviewer": "bob"}]))
    return get_requests, counts


@pytest.fixture
def client(site_page_app, merge_queries, monkeypatch) -> RoleTestClient:
    roles = {
        "visitor": None,
        "member": shell_user(False),
        "librarian": shell_user(True),
        "super_librarian": shell_user(True, is_super_librarian=True),
    }
    role = {"now": "librarian"}
    monkeypatch.setattr("openlibrary.fastapi.shared.site_page.load_shell_user", lambda: roles[role["now"]])
    test_client = RoleTestClient(site_page_app(fastapi_merges.pages, fastapi_merges.router), headers={"x-user": "reader"}, follow_redirects=False)
    test_client.as_role = lambda name: role.update(now=name)
    return test_client


def test_a_visitor_is_sent_to_login(client: RoleTestClient):
    client.as_role("visitor")

    response = client.get("/merges?mode=closed&page=2")

    assert response.status_code == 303
    assert response.headers["location"] == "/account/login?redirect=%2Fmerges%3Fmode%3Dclosed%26page%3D2"


def test_the_queue_renders(client, merge_queries):
    response = client.get("/merges")

    assert response.status_code == 200
    assert "Community Edit Requests" in response.text
    assert "A merge request" in response.text
    assert "please merge" in response.text
    assert 'href="/stats/merges"' in response.text
    assert "<ol-pagination" in response.text


def test_unassigned_request_renders_an_empty_reviewer(client):
    response = client.get("/merges")

    soup = BeautifulSoup(response.text, "html.parser")
    reviewer = soup.select_one(".mr-review-actions__assignee-name")
    assert reviewer is not None
    assert reviewer.get_text(strip=True) == ""


def test_the_submitter_is_escaped_in_the_opened_by_link(client, merge_queries):
    merge_queries[0].return_value.list.return_value = [{**ROWS[0], "submitter": 'x"><script>alert(1)</script>'}]

    response = client.get("/merges")

    assert "<script>alert(1)" not in response.text
    link = BeautifulSoup(response.text, "html.parser").select_one(".mr-details__opened-by a.commenter")
    assert link is not None
    assert link["href"] == '/people/x"><script>alert(1)</script>'
    assert link.get_text() == '@x"><script>alert(1)</script>'


def test_a_super_librarian_gets_merge_controls(client: RoleTestClient):
    client.as_role("super_librarian")

    response = client.get("/merges")

    assert 'class="comment-panel__input"' in response.text
    assert "mr-review-actions__review-btn " in response.text
    assert "mr-review-actions__review-btn hidden" not in response.text
    unassign = BeautifulSoup(response.text, "html.parser").select_one(".mr-review-actions__unassign")
    assert unassign is not None
    assert unassign.name == "button"
    assert unassign["aria-label"] == "Unassign reviewer"


def test_a_librarian_gets_no_merge_controls(client: RoleTestClient):
    client.as_role("librarian")

    response = client.get("/merges")

    assert 'class="comment-panel__input"' not in response.text
    assert "mr-review-actions__review-btn hidden" in response.text


def test_mode_all_renders(client, merge_queries):
    response = client.get("/merges?mode=all")

    assert response.status_code == 200
    assert "Community Edit Requests" in response.text


def test_filters_reach_the_queries(client, merge_queries):
    get_requests, counts = merge_queries

    response = client.get("/merges?mode=closed&submitter=alice&reviewer=bob&order=asc&page=2&limit=50&status=2")

    assert response.status_code == 200
    get_requests.assert_called_once_with(
        page=2,
        limit=50,
        mode="closed",
        submitter="alice",
        reviewer="bob",
        order_by_updated="asc",
        status="2",
    )
    assert counts.call_args_list[0].kwargs == {"mode": "open", "submitter": "alice", "reviewer": "bob"}
    assert counts.call_args_list[1].kwargs == {"mode": "closed", "submitter": "alice", "reviewer": "bob"}


@pytest.mark.parametrize(
    "query",
    [
        "mode=other",
        "mode=CLOSED",
        "order=sideways",
        "page=abc",
        "page=0",
        "page=100001",
        "limit=abc",
        "limit=1001",
        "status=abc",
        "status=99",
    ],
)
def test_invalid_inputs_are_422(client, merge_queries, query):
    response = client.get("/merges?" + query)

    assert response.status_code == 422
    merge_queries[0].assert_not_called()


def test_links_keep_the_query_and_reset_the_page(client):
    response = client.get("/merges?mode=closed&extra=dropped&page=3&order=asc")

    soup = BeautifulSoup(response.text, "html.parser")
    links = {a.get_text(strip=True): a["href"] for a in soup.select(".table-header a")}
    assert links["30 Open"] == "/merges?order=asc"
    assert links["✓alice"] == "/merges?mode=closed&submitter=alice&order=asc"


@pytest.mark.parametrize(
    ("query", "expected_href", "checked"),
    [
        ("", "/merges?reviewer=None", False),
        ("?reviewer=bob", "/merges", False),
        ("?reviewer=None", "/merges", True),
    ],
)
def test_assigned_to_nobody_link(client, query, expected_href, checked):
    response = client.get("/merges" + query)

    soup = BeautifulSoup(response.text, "html.parser")
    link = next(a for a in soup.select("#reviewer-menu-button a.dropdown-item") if "Assigned to nobody" in a.get_text())
    assert link["href"] == expected_href
    checked_span = link.select_one("span.item-checked")
    assert checked_span is not None
    assert ("invisible" in checked_span["class"]) is not checked


def test_post_dispatches_a_create_request(client, monkeypatch):
    cast(FastAPI, client.app).dependency_overrides[require_librarian] = lambda: AuthenticatedUser(
        username="librarian", user_key="/people/librarian", timestamp=""
    )
    seen = []
    monkeypatch.setattr(fastapi_merges, "create_request", lambda *args: seen.append(args) or 12)

    response = client.post("/merges", json={"rtype": "create-request", "action": "create-pending", "mr_type": 1, "olids": "OL1W,OL2W"})

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "id": 12, "reviewer": None, "newStatus": None}
    assert seen == [("librarian", "create-pending", 1, "OL1W,OL2W", None, None)]


def test_post_without_a_session_is_401(client: RoleTestClient):
    response = client.post("/merges", json={"rtype": "create-request"})

    assert response.status_code == 401


def test_concurrent_requests_do_not_read_webpy_leftovers(
    site_page_app: Callable[..., FastAPI],
    merge_queries,
    webpy_leftovers: str,
    fetch_concurrently: Callable[[FastAPI, list[tuple[str, dict[str, str]]]], list[httpx2.Response]],
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr("openlibrary.fastapi.shared.site_page.load_shell_user", lambda: shell_user(True))
    requests = [(f"/merges?mode={'closed' if i % 2 else 'open'}&reviewer=request-{i}", {"x-user": "reader"}) for i in range(12)]
    responses = fetch_concurrently(site_page_app(fastapi_merges.pages), requests)
    for i, response in enumerate(responses):
        assert response.status_code == 200
        assert webpy_leftovers not in response.text
        assert set(re.findall(r"reviewer=request-(\d+)", response.text)) == {str(i)}
