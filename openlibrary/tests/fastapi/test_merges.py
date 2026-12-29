"""The /merges community edit request queue on FastAPI."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from unittest.mock import MagicMock

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from openlibrary.core.edits import CommunityEditsQueue
from openlibrary.core.shell.user import ShellUser
from openlibrary.fastapi import merges as fastapi_merges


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


def shell_user(is_librarian: bool, *, is_super_librarian: bool = False, is_in_super_librarian_group: bool = False) -> ShellUser:
    return ShellUser(
        key="/people/u",
        displayname="u",
        created=None,
        ia_id=None,
        is_librarian=is_librarian,
        is_super_librarian=is_super_librarian,
        open_merges_count=0,
        is_in_super_librarian_group=is_in_super_librarian_group,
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
        "super_librarian": shell_user(True, is_super_librarian=True, is_in_super_librarian_group=True),
        "admin": shell_user(True, is_super_librarian=True),
        "admin_super_librarian": shell_user(True, is_super_librarian=True, is_in_super_librarian_group=True),
    }
    role = {"now": "librarian"}
    monkeypatch.setattr("openlibrary.fastapi.shared.site_page.load_shell_user", lambda: roles[role["now"]])
    test_client = RoleTestClient(site_page_app(fastapi_merges.pages), headers={"x-user": "reader"}, follow_redirects=False)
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


def test_an_admin_without_super_librarian_gets_no_merge_controls(client: RoleTestClient):
    client.as_role("admin")

    response = client.get("/merges")

    assert 'class="comment-panel__input"' not in response.text
    assert "mr-review-actions__review-btn hidden" in response.text


def test_an_admin_in_both_groups_gets_merge_controls(client: RoleTestClient):
    client.as_role("admin_super_librarian")

    response = client.get("/merges")

    assert 'class="comment-panel__input"' in response.text
    assert "mr-review-actions__review-btn hidden" not in response.text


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
    ("query", "detail"),
    [
        ("mode=other", 'Invalid mode parameter: "other".'),
        ("order=sideways", 'Invalid order parameter: "sideways".'),
        ("page=abc", 'Invalid page parameter: "abc".'),
        ("limit=abc", 'Invalid limit parameter: "abc".'),
    ],
)
def test_invalid_inputs_are_400(client, merge_queries, query, detail):
    response = client.get("/merges?" + query)

    assert response.status_code == 400
    assert detail in response.json()["detail"]
    merge_queries[0].assert_not_called()


def test_links_keep_the_query_and_reset_the_page(client):
    response = client.get("/merges?mode=closed&extra=kept&page=3&order=asc")

    soup = BeautifulSoup(response.text, "html.parser")
    links = {a.get_text(strip=True): a["href"] for a in soup.select(".table-header a")}
    assert links["30 Open"] == "/merges?mode=open&extra=kept&order=asc"
    assert links["✓alice"] == "/merges?mode=closed&extra=kept&order=asc&submitter=alice"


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
    seen = []
    monkeypatch.setattr(fastapi_merges, "process_merge_request", lambda rtype, data: seen.append((rtype, data)) or {"status": "ok"})

    response = client.post("/merges", json={"rtype": "create-request", "action": "create-pending", "olids": "OL1W,OL2W"})

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert seen == [("create-request", {"action": "create-pending", "olids": "OL1W,OL2W"})]


def test_post_requires_a_librarian(client: RoleTestClient):
    client.as_role("member")

    response = client.post("/merges", json={"rtype": "create-request"})

    assert response.status_code == 401
