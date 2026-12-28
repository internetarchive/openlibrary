"""`/works/merge`: the librarian work merge page."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openlibrary.core.shell.user import ShellUser
from openlibrary.fastapi import merge_works as fastapi_merge_works


class RoleTestClient(TestClient):
    """A client whose shell-user role a test can switch mid-test."""

    as_role: Callable[[str], None]


def shell_user(*, is_librarian: bool, is_super_librarian: bool = False) -> ShellUser:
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
def client(site_page_app: Callable[..., Any], monkeypatch: pytest.MonkeyPatch) -> RoleTestClient:
    roles = {
        "visitor": None,
        "member": shell_user(is_librarian=False),
        "librarian": shell_user(is_librarian=True),
        "super_librarian": shell_user(is_librarian=True, is_super_librarian=True),
    }
    role = {"now": "librarian"}
    monkeypatch.setattr("openlibrary.fastapi.shared.site_page.load_shell_user", lambda: roles[role["now"]])
    test_client = RoleTestClient(site_page_app(fastapi_merge_works.pages), headers={"x-user": "reader"}, follow_redirects=False)
    test_client.as_role = lambda name: role.update(now=name)
    return test_client


def test_visitor_gets_401(client: RoleTestClient):
    client.as_role("visitor")

    assert client.get("/works/merge").status_code == 401


def test_non_librarian_gets_403(client: RoleTestClient):
    client.as_role("member")

    assert client.get("/works/merge").status_code == 403


def test_librarian_gets_the_merge_page(client: RoleTestClient):
    response = client.get("/works/merge?records=OL1W,OL2W")

    assert response.status_code == 200
    assert "<title>Merge Works | Open Library</title>" in response.text
    assert 'class="full-width"' in response.text
    assert '<script type="module" src="/static/build/components/production/ol-MergeUI.js"></script>' in response.text
    assert '<ol-merge-ui canmerge="false"></ol-merge-ui>' in response.text


def test_super_librarian_can_merge_and_gets_attributes(client: RoleTestClient):
    client.as_role("super_librarian")

    response = client.get("/works/merge?mrid=7&primary=OL1W")

    assert response.status_code == 200
    assert '<ol-merge-ui canmerge="true" mrid="7" primary="OL1W"></ol-merge-ui>' in response.text


def test_empty_mrid_and_primary_are_left_off(client: RoleTestClient):
    response = client.get("/works/merge?mrid=&primary=")

    assert response.status_code == 200
    assert '<ol-merge-ui canmerge="false"></ol-merge-ui>' in response.text


def test_attributes_are_escaped(client: RoleTestClient):
    response = client.get('/works/merge?primary="><script>alert(1)</script>')

    assert response.status_code == 200
    assert "<script>alert(1)</script>" not in response.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text
