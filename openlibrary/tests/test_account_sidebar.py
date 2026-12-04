"""Render tests for the My Books sidebar in owner vs visitor states.

The sidebar shows different blocks depending on whether the viewer owns the
page (owners_page) and whether the reading log is public (public):
- owners: everything (profile + tools, primary nav, goal, shelves, lists,
  secondary nav)
- public visitors: profile (no "Hi"), "Books" nav,
  shelves, lists — but no goal, notes, loans, privacy link or "My" labels
- private visitors: profile header (avatar + name) and lists only

These tests render ``account/sidebar.html`` with stubbed template globals.
"""

import time as time_module
from pathlib import Path
from types import SimpleNamespace

from web.template import Template


def _gettext_stub(s, **kwargs):
    return s % kwargs if kwargs else s


def render_sidebar(username="someuser", key="mybooks", owners_page=False, public=False, counts=None, lists=None, current_goal=None):
    text = Path("openlibrary/templates/account/sidebar.html").read_text(encoding="utf-8")
    template = Template(
        text,
        "account/sidebar.html",
        globals={
            "time": time_module.time,
            "_": _gettext_stub,
            "ctx": SimpleNamespace(path="/people/someuser/books", get=lambda key, default=None: default),
            "macros": SimpleNamespace(
                icon=lambda name, **kwargs: f'<svg data-icon="{name}"></svg>',
            ),
            "ungettext": lambda s, p, n, **kwargs: (s if n == 1 else p) % kwargs,
            "current_year": lambda: 2026,
            "shelf_ids": lambda: {
                "currently-reading": 1,
                "want-to-read": 2,
                "already-read": 3,
                "stopped-reading": 4,
            },
        },
    )
    return str(
        template(
            username,
            key,
            owners_page,
            public,
            counts if counts is not None else {},
            lists if lists is not None else [],
            {},
            current_goal,
        )
    )


class FakeList(dict):
    def __init__(self, key, name):
        super().__init__(name=name)
        self.key = key
        self.seeds = []


FULL_COUNTS = {
    "currently-reading": 1,
    "want-to-read": 2,
    "already-read": 3,
    "stopped-reading": 0,
    "notes": 4,
    "observations": 5,
    "following": 6,
    "followers": 7,
}


def test_owner_sees_everything():
    html = render_sidebar(owners_page=True, public=True, counts=FULL_COUNTS)
    assert "Hi," in html
    assert "/account/privacy" in html
    assert "Public profile" in html
    assert "My Books" in html
    assert "My Feed" in html
    assert "2026 Reading Goal" in html
    assert "Bookshelves" in html
    assert "My lists" in html


def test_owner_section_order():
    html = render_sidebar(owners_page=True, public=True, counts=FULL_COUNTS)
    labels = [
        "My Books",
        "Loans &amp; History",
        "Bookshelves",
        "2026 Reading Goal",
        "My Notes",
        "My Reviews",
        "My lists",
        "My Feed",
        "My Reading Stats",
        "Import your data",
        "Export your data",
    ]
    positions = [html.index(label) for label in labels]
    assert positions == sorted(positions)


def test_owner_privacy_status_links_to_settings():
    for public, label, other in [(True, "Public profile", "Private profile"), (False, "Private profile", "Public profile")]:
        html = render_sidebar(owners_page=True, public=public, counts=FULL_COUNTS)
        assert f">{label}</a>" in html
        assert other not in html
        assert "sb-privacy-link" in html


def test_public_visitor_has_no_owner_content():
    html = render_sidebar(owners_page=False, public=True, counts=FULL_COUNTS)
    # Profile header without the owner's greeting voice
    assert "Hi," not in html
    assert "someuser" in html
    # No privacy settings links for visitors
    assert "/account/privacy" not in html
    assert "Private profile" not in html
    assert "Public profile" not in html
    # Neutral labels, owner links gone
    assert "My Books" not in html
    assert "My Feed" not in html
    assert "My Reading Stats" not in html
    assert "Import your data" not in html
    assert "Export your data" not in html
    assert "Reading Goal" not in html
    assert "Notes" not in html
    assert "Loans" not in html
    # Shelves and lists stay
    assert "Bookshelves" in html
    assert "Lists" in html


def test_private_visitor_sees_profile_and_lists():
    html = render_sidebar(owners_page=False, public=False, counts={}, lists=[])
    assert "someuser" in html
    assert "Hi," not in html
    # No privacy settings, no follow counts
    assert "/account/privacy" not in html
    assert "Following" not in html
    assert "Followers" not in html
    assert "Bookshelves" not in html
    assert "Reading Goal" not in html
    assert "Notes" not in html
    assert "Lists" in html
    assert "All lists" in html


def test_zero_follow_counts_are_shown():
    html = render_sidebar(owners_page=True, public=True, counts=FULL_COUNTS | {"following": 0, "followers": 0})
    assert "0 Following" in html
    assert "0 Followers" in html


def test_single_follower_is_singular():
    html = render_sidebar(owners_page=True, public=True, counts=FULL_COUNTS | {"following": 1, "followers": 1})
    assert "1 Following" in html
    assert "1 Follower" in html
    assert "1 Followers" not in html


def test_lists_are_capped_with_total():
    lists = [FakeList(f"/people/someuser/lists/OL{i}L", f"List {i}") for i in range(7)]
    html = render_sidebar(owners_page=True, counts=FULL_COUNTS, lists=lists)
    assert "List 4" in html
    assert "List 5" not in html
    assert "All 7 lists" in html


def test_goal_shows_progress_and_year():
    html = render_sidebar(owners_page=True, counts=FULL_COUNTS, current_goal=SimpleNamespace(goal=12, books_read=3))
    assert "2026 Reading Goal" in html
    assert "3 of 12 books read" in html
    assert "/people/someuser/books/already-read/year/2026" in html
    assert "--progress-width: 25%" in html


def test_mobile_menu_is_labelled_for_every_viewer():
    assert "My Books menu" in render_sidebar(owners_page=True, counts=FULL_COUNTS)
    for public, counts in [(True, FULL_COUNTS), (False, {})]:
        html = render_sidebar(public=public, counts=counts)
        assert "mobile-sidebar-trigger" in html
        assert "someuser's books" in html or "someuser&#39;s books" in html
