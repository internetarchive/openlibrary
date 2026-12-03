"""The ``/people/<name>/followers`` and ``/following`` pages on FastAPI, and their web.py handler.

Both servers render the same body through ``render_follows_page`` until ops
routes these paths to FastAPI. The shell around the pages is tested in
``test_site_page.py``.
"""

import datetime as dt
from types import SimpleNamespace

import pytest
import web
from fastapi.testclient import TestClient

from openlibrary.core.follows import PubSub
from openlibrary.fastapi.account import pages
from openlibrary.plugins.upstream import account as legacy_account


def follow_row(subscriber: str, publisher: str) -> dict:
    """A row as ``PubSub.get_followers_sync`` and ``get_following_sync`` return it."""
    return {
        "subscriber": subscriber,
        "publisher": publisher,
        "disabled": False,
        "created": dt.datetime(2026, 1, 1, 12),
        "updated": dt.datetime(2026, 1, 1, 12),
    }


#: The counts the sidebar and the breadcrumb read by key; a missing one fails under StrictUndefined.
COUNTS = {
    "followers": 1,
    "following": 1,
    "want-to-read": 4,
    "currently-reading": 0,
    "already-read": 7,
    "stopped-reading": 0,
    "notes": 0,
    "observations": 0,
}


def rows(html: str) -> list[str]:
    """The follow rows in a rendered page."""
    return html.split('class="follow-row"')[1:]


@pytest.fixture
def follows_page(site_page_app, monkeypatch):
    """The follows pages, with storage and the member's document faked.

    The route loads ``/people/<name>`` to tell a member from an unknown name,
    so ``site.get()`` is stubbed here: the shared ``FakeSite`` knows only the
    viewer, not the person whose page is requested.
    """
    page = SimpleNamespace(
        users={"/people/testuser": SimpleNamespace(key="/people/testuser")},
        counts=dict(COUNTS),
        followers=[],
        following=[],
        mb={},
        calls=[],
    )

    class FakeMyBooks:
        """``MyBooksTemplate`` for one test: the page's data without infogami or the reading log."""

        def __init__(self, username: str, key: str) -> None:
            self.username = username
            self.user = SimpleNamespace(key=f"/people/{username}")
            self.key = key
            self.me = None
            self.is_my_page = False
            self.is_public = True
            self.is_subscribed = -1
            self.lists: list[dict] = []
            self.current_goal = None
            self.counts = dict(page.counts)
            for name, value in page.mb.items():
                setattr(self, name, value)

        def get_pending_action_banner(self, cookie: str | None = None) -> str:
            return ""

    class StubSite:
        def get(self, key: str):
            return page.users.get(key)

    def get_followers(publisher: str, limit: int | None = None, offset: int = 0):
        page.calls.append(("followers", publisher, limit, offset))
        return page.followers

    def get_following(subscriber: str, limit: int | None = None, offset: int = 0, exclude_disabled: bool = False):
        page.calls.append(("following", subscriber, limit, offset))
        return page.following

    monkeypatch.setattr(PubSub, "count_followers_sync", lambda publisher: page.counts["followers"])
    monkeypatch.setattr(PubSub, "count_following_sync", lambda subscriber: page.counts["following"])
    monkeypatch.setattr(PubSub, "get_followers_sync", get_followers)
    monkeypatch.setattr(PubSub, "get_following_sync", get_following)
    monkeypatch.setattr("openlibrary.fastapi.account.MyBooksTemplate", FakeMyBooks)
    monkeypatch.setattr("openlibrary.plugins.upstream.account.MyBooksTemplate", FakeMyBooks)
    monkeypatch.setattr("openlibrary.fastapi.account.site", SimpleNamespace(get=StubSite))
    page.client = TestClient(site_page_app(pages))
    return page


def test_followers_page_lists_who_follows_the_member(follows_page):
    follows_page.followers = [follow_row("alice", "testuser")]
    response = follows_page.client.get("/people/testuser/followers")

    assert response.status_code == 200
    html = response.text
    assert "<title>Followers | Open Library</title>" in html
    # The row names the subscriber, the person who follows this member
    assert '<a href="/people/alice/books"' in rows(html)[0]
    assert 'src="/people/alice/avatar"' in rows(html)[0]
    # The My Books shell around the list
    assert 'class="mybooks-menu"' in html
    assert "<strong>1</strong> Followers" in html
    assert "<strong>1</strong> Following" in html


def test_following_page_lists_who_the_member_follows(follows_page):
    follows_page.following = [follow_row("testuser", "bob")]
    html = follows_page.client.get("/people/testuser/following").text

    assert "<title>Following | Open Library</title>" in html
    # The row names the publisher, the person this member follows
    assert '<a href="/people/bob/books"' in rows(html)[0]


def test_own_following_page_offers_unfollow_buttons(follows_page):
    follows_page.mb = {"me": SimpleNamespace(key="/people/testuser"), "is_my_page": True}
    follows_page.following = [follow_row("testuser", "bob")]
    html = follows_page.client.get("/people/testuser/following").text

    assert 'action="/people/testuser/follows.json"' in html
    assert '<input type="hidden" value="1" name="state" />' in html
    assert "Unfollow" in html


def test_own_followers_page_has_no_unfollow_buttons(follows_page):
    follows_page.mb = {"me": SimpleNamespace(key="/people/testuser"), "is_my_page": True}
    follows_page.followers = [follow_row("alice", "testuser")]
    html = follows_page.client.get("/people/testuser/followers").text

    assert "Unfollow" not in html
    assert "follows.json" not in html


def test_logged_in_visitor_gets_a_follow_button(follows_page):
    follows_page.mb = {"me": SimpleNamespace(key="/people/visitor"), "is_subscribed": False}
    follows_page.followers = [follow_row("alice", "testuser")]
    html = follows_page.client.get("/people/testuser/followers").text

    assert 'action="/people/visitor/follows.json"' in html
    assert ">Follow</button>" in html


def test_page_is_clamped_to_the_last_page(follows_page):
    follows_page.counts["followers"] = 60
    follows_page.followers = [follow_row("alice", "testuser")]
    html = follows_page.client.get("/people/testuser/followers?page=99").text

    assert follows_page.calls == [("followers", "testuser", 25, 50)]
    assert 'total-pages="3" current-page="3"' in html


@pytest.mark.parametrize("page", ["0", "abc", "-1"])
def test_bad_page_number_shows_the_first_page(page, follows_page):
    follows_page.counts["followers"] = 60
    follows_page.followers = [follow_row("alice", "testuser")]
    html = follows_page.client.get(f"/people/testuser/followers?page={page}").text

    assert follows_page.calls == [("followers", "testuser", 25, 0)]
    assert 'current-page="1"' in html


def test_empty_list_says_there_is_nothing_to_see(follows_page):
    html = follows_page.client.get("/people/testuser/following").text

    assert "There is nothing to see here yet." in html
    assert "ol-pagination-wrapper" not in html


def test_unknown_member_is_not_found(follows_page):
    del follows_page.users["/people/testuser"]
    response = follows_page.client.get("/people/testuser/followers")

    assert response.status_code == 404
    assert "User testuser" in response.text
    assert follows_page.calls == []


def test_not_found_escapes_the_username_it_echoes(follows_page):
    response = follows_page.client.get("/people/%3Cimg%20src%3Dx%20onerror%3Dalert(1)%3E/followers")

    assert response.status_code == 404
    assert "<img" not in response.text
    assert "&lt;img" in response.text


@pytest.mark.parametrize(
    ("key", "rows_for_key", "url", "shown"),
    [
        ("followers", [follow_row("alice", "testuser")], "/people/testuser/followers", "alice"),
        ("following", [follow_row("testuser", "bob")], "/people/testuser/following", "bob"),
    ],
)
def test_webpy_handler_renders_the_fastapi_body(key, rows_for_key, url, shown, follows_page, request_context_fixture, monkeypatch):
    """Until web.py's handler is retired, both servers render the same page body."""
    request_context_fixture(lang="en")
    setattr(follows_page, key, rows_for_key)
    for name, value in {"path": url, "fullpath": url, "env": {"QUERY_STRING": "", "REQUEST_METHOD": "GET"}}.items():
        monkeypatch.setattr(web.ctx, name, value, raising=False)

    body = str(legacy_account.my_follows().GET("testuser", key))

    assert f'href="/people/{shown}/books"' in body
    assert body in follows_page.client.get(url).text
    assert "<title>" not in body  # the shell adds it, from the handler's title


def test_concurrent_requests_each_get_only_their_own_page(follows_page, site_page_app, webpy_leftovers, fetch_concurrently, monkeypatch):
    """Each page shows its own member, rows and path: never another request's, or web.py's leftovers."""
    n = 12
    names = [f"member-{i:02d}" for i in range(n)]
    follows_page.users = {f"/people/{name}": SimpleNamespace(key=f"/people/{name}") for name in names}
    follows_page.counts.update(followers=60, following=60)
    follows_page.mb = {"me": SimpleNamespace(key="/people/visitor"), "is_subscribed": False}
    monkeypatch.setattr(PubSub, "get_followers_sync", lambda publisher, limit=None, offset=0: [follow_row(f"fan-of-{publisher}", publisher)])
    monkeypatch.setattr(
        PubSub, "get_following_sync", lambda subscriber, limit=None, offset=0, exclude_disabled=False: [follow_row(subscriber, f"idol-of-{subscriber}")]
    )
    urls = [f"/people/{name}/{'followers' if i % 2 else 'following'}?page={i % 3 + 1}" for i, name in enumerate(names)]

    responses = fetch_concurrently(site_page_app(pages), [(url, {}) for url in urls])

    for i, (url, response) in enumerate(zip(urls, responses, strict=True)):
        html = response.text
        assert response.status_code == 200
        assert webpy_leftovers not in html
        assert f'data-resumeurl="{url}"' in html
        shown = f"fan-of-{names[i]}" if i % 2 else f"idol-of-{names[i]}"
        assert f'href="/people/{shown}/books"' in rows(html)[0]
        assert not any(other in html for j, other in enumerate(names) if j != i)
