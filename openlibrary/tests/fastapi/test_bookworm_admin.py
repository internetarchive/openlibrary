"""The BookWorm feed-registry admin UI (#14977): who gets in, what the monitor
page shows, that no secret leaks, and that every mutation does the right thing
behind the CSRF/admin gates."""

from __future__ import annotations

import datetime as dt
from unittest.mock import Mock
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient
from psycopg.errors import UniqueViolation

from openlibrary.bookworm import admin as admin_mod
from openlibrary.bookworm.admin import FeedRunStats, FeedUrlConflict
from openlibrary.bookworm.registry import FeedRegistry
from openlibrary.core.shell.user import ShellUser
from openlibrary.fastapi import bookworm

FEEDS = "/imports/feeds"
# Same-origin headers a browser form POST carries; TestClient's host is "testserver".
SAME_ORIGIN = {"origin": "http://testserver"}


def shell_user(is_admin: bool) -> ShellUser:
    return ShellUser(
        key="/people/u",
        created=None,
        ia_id=None,
        is_librarian=True,
        is_super_librarian=is_admin,
        open_merges_count=0,
        is_admin=is_admin,
        needs_review_count=0,
    )


def fake_feed(
    *,
    id: int = 1,
    provider_name: str = "lenny",
    url: str = "https://lenny.example/opds",
    feed_type: str = "opds",
    status: str = "active",
    last_updated: dt.datetime | None = None,
    data: dict | None = None,
) -> FeedRegistry:
    blob = {"id_strategy": "self_link", "cursor_style": "modified_since", "status": status}
    if data:
        blob.update(data)
    return FeedRegistry(
        id=id,
        provider_name=provider_name,
        url=url,
        feed_type=feed_type,
        last_updated=last_updated,
        data=blob,
        created=dt.datetime(2026, 1, 1),
        updated=dt.datetime(2026, 1, 2),
    )


@pytest.fixture
def client(site_page_app, monkeypatch):
    """The admin UI, as the role named in ``as_role`` sees it (default: admin)."""
    roles = {"visitor": None, "nonadmin": shell_user(False), "admin": shell_user(True)}
    role = {"now": "admin"}
    monkeypatch.setattr("openlibrary.fastapi.shared.site_page.load_shell_user", lambda: roles[role["now"]])
    # Keep every test off the network and the DB unless it opts in.
    monkeypatch.setattr(bookworm.FeedRegistry, "all", staticmethod(list))

    async def _no_stats(batch_names):
        return {}

    monkeypatch.setattr(bookworm.admin, "feed_run_stats", _no_stats)

    test_client = TestClient(site_page_app(bookworm.pages), follow_redirects=False)
    test_client.as_role = lambda name: role.update(now=name)  # type: ignore[attr-defined]
    return test_client


@pytest.fixture(autouse=True)
def _clear_inflight():
    """The harvest in-flight guard is a module global; keep it from leaking across tests."""
    bookworm._harvesting.clear()
    yield
    bookworm._harvesting.clear()


# --- auth gating (S1) ------------------------------------------------------


def test_visitor_is_sent_to_login(client):
    client.as_role("visitor")
    response = client.get(FEEDS)
    assert response.status_code == 303
    assert response.headers["location"] == f"/account/login?redirect={FEEDS}"


def test_logged_in_non_admin_gets_403(client):
    client.as_role("nonadmin")
    assert client.get(FEEDS).status_code == 403


def test_admin_gets_in(client):
    client.as_role("admin")
    assert client.get(FEEDS).status_code == 200


def test_mutation_is_admin_gated(client):
    """A non-admin POST is refused before any work -- hard 403, not a soft hide."""
    client.as_role("nonadmin")
    response = client.post(f"{FEEDS}/1/status", data={"feed_status": "active"}, headers=SAME_ORIGIN)
    assert response.status_code == 403


# --- CSRF (S3) -------------------------------------------------------------


def test_mutation_without_origin_is_refused(client):
    response = client.post(f"{FEEDS}/register", data={"provider_name": "x", "url": "https://x/opds"})
    assert response.status_code == 403


def test_mutation_cross_origin_is_refused(client):
    response = client.post(
        f"{FEEDS}/register",
        data={"provider_name": "x", "url": "https://x/opds"},
        headers={"origin": "https://evil.example"},
    )
    assert response.status_code == 403


# --- monitor page (M1-M4, S2) ---------------------------------------------


def test_monitor_lists_feeds_with_status_and_cursor(client, monkeypatch):
    feeds = [
        fake_feed(id=1, provider_name="lenny", status="active", last_updated=dt.datetime(2026, 9, 1)),
        fake_feed(id=2, provider_name="gutenberg", url="https://g/opds", status="pending", last_updated=None),
    ]
    monkeypatch.setattr(bookworm.FeedRegistry, "all", staticmethod(lambda: feeds))

    async def _stats(batch_names):
        return {
            "lenny-opds": FeedRunStats(by_status={"pending": 5, "created": 3, "failed": 1}, total=9, last_harvest=dt.datetime(2026, 9, 2), last_error="no-author")
        }

    monkeypatch.setattr(bookworm.admin, "feed_run_stats", _stats)

    html = client.get(FEEDS).text
    assert "<title>BookWorm Feed Registry | Open Library</title>" in html
    # Both feeds and their URLs.
    assert "lenny" in html
    assert "gutenberg" in html
    assert "https://lenny.example/opds" in html
    # pending vs active is made obvious, and pending says it is off cron.
    assert "not on cron" in html
    # per-feed run stats (M3): staged/created/failed, last harvest, last error.
    assert "no-author" in html
    assert "2026-09-02" in html
    # cursor shown for the seeded feed, and the unseeded one flagged.
    assert "2026-09-01" in html
    assert "full backfill" in html
    # created/updated are shown (M1 lists them).
    assert "2026-01-01" in html  # created
    assert "2026-01-02" in html  # updated


def test_monitor_shows_nav_tab_and_batch_progress(client, monkeypatch):
    """The import-admin tabs include a selected Feeds tab, and a harvested feed links to its batch bar."""
    monkeypatch.setattr(bookworm.FeedRegistry, "all", staticmethod(lambda: [fake_feed(id=1, provider_name="lenny")]))

    async def _stats(batch_names):
        return {"lenny-opds": FeedRunStats(by_status={"created": 1200, "failed": 3}, total=1203, batch_id=77)}

    monkeypatch.setattr(bookworm.admin, "feed_run_stats", _stats)

    html = client.get(FEEDS).text
    # The shared import-admin tabs, with Feeds selected.
    assert '<a data-ol-link-track="BatchImportNav|Feeds" href="/imports/feeds">' in html
    assert '<li class="selected">' in html
    # The feed links to its batch, and the bar's segments to the batch filtered by status.
    assert '<a href="/imports/batches/77">Batch #77</a>' in html
    assert 'href="/imports/batches/77?status=created"' in html
    assert 'href="/imports/batches/77?status=failed"' in html


def test_auth_config_key_name_shows_but_secret_never_does(client, monkeypatch):
    """Only the config-key NAME is rendered; the blob's secret-looking fields never are (S2)."""
    feed = fake_feed(data={"username_from_config": "standard_ebooks_feed", "password": "SUPERSECRETVALUE", "token": "tok_live_abc123"})
    monkeypatch.setattr(bookworm.FeedRegistry, "all", staticmethod(lambda: [feed]))

    html = client.get(FEEDS).text
    assert "standard_ebooks_feed" in html  # the key NAME
    assert "SUPERSECRETVALUE" not in html  # never a resolved/stored secret
    assert "tok_live_abc123" not in html


# --- register (W1) ---------------------------------------------------------


def test_register_new_feed(client, monkeypatch):
    monkeypatch.setattr(bookworm.FeedRegistry, "find", staticmethod(lambda provider_name, url: None))
    registered = {}

    def _register(provider_name, url, **kwargs):
        registered.update(provider_name=provider_name, url=url, **kwargs)
        return fake_feed(id=7, provider_name=provider_name, url=url, status="pending")

    monkeypatch.setattr(bookworm.FeedRegistry, "register", staticmethod(_register))

    response = client.post(
        f"{FEEDS}/register",
        data={"provider_name": "acme", "url": "https://acme/opds", "cursor_style": "client", "username_from_config": "acme_key"},
        headers=SAME_ORIGIN,
    )
    assert response.status_code == 303
    assert registered["provider_name"] == "acme"
    # The auth config key is stored by NAME only, in the data blob.
    assert registered["data"] == {"username_from_config": "acme_key"}
    assert "flash" in response.cookies


def test_register_rejects_unknown_cursor_style(client):
    response = client.post(
        f"{FEEDS}/register",
        data={"provider_name": "acme", "url": "https://acme/opds", "cursor_style": "bogus"},
        headers=SAME_ORIGIN,
    )
    assert response.status_code == 303
    assert "error" in response.cookies.get("flash", "") or "error" in _flash(response)


def _flash(response) -> str:
    return unquote(response.cookies.get("flash", ""))


# --- status (W2) -----------------------------------------------------------


def test_activate_feed(client, monkeypatch):
    monkeypatch.setattr(bookworm.FeedRegistry, "get_by_id", staticmethod(lambda feed_id: fake_feed(id=feed_id, status="pending")))
    calls = []
    monkeypatch.setattr(bookworm.FeedRegistry, "set_status", staticmethod(lambda feed_id, status: calls.append((feed_id, status))))

    response = client.post(f"{FEEDS}/3/status", data={"feed_status": "active"}, headers=SAME_ORIGIN)
    assert response.status_code == 303
    assert calls == [(3, "active")]


def test_status_rejects_unknown_value(client):
    response = client.post(f"{FEEDS}/3/status", data={"feed_status": "deleted"}, headers=SAME_ORIGIN)
    assert response.status_code == 303
    assert "error" in _flash(response).lower() or "Unknown status" in _flash(response)


# --- edit URL + stale-row gotcha (W3) --------------------------------------


def test_edit_url_moves_row_in_place(client, monkeypatch):
    monkeypatch.setattr(bookworm.FeedRegistry, "get_by_id", staticmethod(lambda feed_id: fake_feed(id=feed_id, url="https://old/opds")))
    moved = {}

    async def _set_url(feed_id, provider_name, url):
        moved.update(feed_id=feed_id, provider_name=provider_name, url=url)

    monkeypatch.setattr(bookworm.admin, "set_feed_url", _set_url)

    response = client.post(f"{FEEDS}/5/url", data={"url": "https://new/opds"}, headers=SAME_ORIGIN)
    assert response.status_code == 303
    assert moved == {"feed_id": 5, "provider_name": "lenny", "url": "https://new/opds"}


def test_edit_url_conflict_is_reported(client, monkeypatch):
    monkeypatch.setattr(bookworm.FeedRegistry, "get_by_id", staticmethod(lambda feed_id: fake_feed(id=feed_id, url="https://old/opds")))

    async def _conflict(feed_id, provider_name, url):
        raise FeedUrlConflict(99)

    monkeypatch.setattr(bookworm.admin, "set_feed_url", _conflict)

    response = client.post(f"{FEEDS}/5/url", data={"url": "https://taken/opds"}, headers=SAME_ORIGIN)
    assert response.status_code == 303
    assert "#99" in _flash(response)


# --- cursor (W4) -----------------------------------------------------------


def test_clear_cursor(client, monkeypatch):
    monkeypatch.setattr(bookworm.FeedRegistry, "get_by_id", staticmethod(lambda feed_id: fake_feed(id=feed_id)))
    seen = {}

    async def _set_cursor(feed_id, value):
        seen["value"] = value

    monkeypatch.setattr(bookworm.admin, "set_feed_cursor", _set_cursor)

    response = client.post(f"{FEEDS}/5/cursor", data={"cursor": ""}, headers=SAME_ORIGIN)
    assert response.status_code == 303
    assert seen["value"] is None  # cleared → re-harvest from scratch


def test_reseed_cursor_to_date(client, monkeypatch):
    monkeypatch.setattr(bookworm.FeedRegistry, "get_by_id", staticmethod(lambda feed_id: fake_feed(id=feed_id)))
    seen = {}

    async def _set_cursor(feed_id, value):
        seen["value"] = value

    monkeypatch.setattr(bookworm.admin, "set_feed_cursor", _set_cursor)

    response = client.post(f"{FEEDS}/5/cursor", data={"cursor": "2026-08-28"}, headers=SAME_ORIGIN)
    assert response.status_code == 303
    assert seen["value"] == dt.datetime(2026, 8, 28)


def test_reseed_rejects_bad_date(client, monkeypatch):
    monkeypatch.setattr(bookworm.FeedRegistry, "get_by_id", staticmethod(lambda feed_id: fake_feed(id=feed_id)))
    response = client.post(f"{FEEDS}/5/cursor", data={"cursor": "not-a-date"}, headers=SAME_ORIGIN)
    assert response.status_code == 303
    assert "YYYY-MM-DD" in _flash(response)


# --- force full re-import (W6) ---------------------------------------------


def test_reimport_resets_the_feed(client, monkeypatch):
    monkeypatch.setattr(bookworm.FeedRegistry, "get_by_id", staticmethod(lambda feed_id: fake_feed(id=feed_id, provider_name="gutenberg")))
    seen = {}

    async def _reset_feed(feed):
        seen["id"] = feed.id
        return 1203

    monkeypatch.setattr(bookworm.admin, "reset_feed", _reset_feed)

    response = client.post(f"{FEEDS}/5/reimport", headers=SAME_ORIGIN)
    assert response.status_code == 303
    assert response.headers["location"] == FEEDS
    assert seen["id"] == 5
    assert "Cleared 1203 records from gutenberg" in _flash(response)


def test_reimport_of_unknown_feed_is_404(client, monkeypatch):
    monkeypatch.setattr(bookworm.FeedRegistry, "get_by_id", staticmethod(lambda feed_id: None))
    response = client.post(f"{FEEDS}/9/reimport", headers=SAME_ORIGIN)
    assert response.status_code == 404


def test_reimport_is_cross_origin_refused(client):
    response = client.post(f"{FEEDS}/5/reimport")
    assert response.status_code == 403


# --- preview (W5): dry-run, bounded, no cursor move ------------------------


def test_preview_is_dry_run_bounded(client, monkeypatch):
    monkeypatch.setattr(bookworm.FeedRegistry, "get_by_id", staticmethod(lambda feed_id: fake_feed(id=feed_id)))
    monkeypatch.setattr(bookworm, "setup_requests", lambda: None)
    captured = {}

    def _harvest_feed(feed, **kwargs):
        captured.update(kwargs)
        return {"feed": feed.provider_name, "records": 11, "dry_run": True}

    monkeypatch.setattr(bookworm.harvest, "harvest_feed", _harvest_feed)

    response = client.post(f"{FEEDS}/5/preview", headers=SAME_ORIGIN)
    assert response.status_code == 303
    # A preview must never write and never advance the cursor.
    assert captured.get("dry_run") is True
    assert captured.get("max_pages") == bookworm.PREVIEW_MAX_PAGES
    assert "11" in _flash(response)


# --- harvest (W6): background, never max_pages (cursor trap) ----------------


def test_harvest_runs_in_background(client, monkeypatch):
    monkeypatch.setattr(bookworm.FeedRegistry, "get_by_id", staticmethod(lambda feed_id: fake_feed(id=feed_id)))
    run = Mock()
    monkeypatch.setattr(bookworm, "_run_single_harvest", run)

    response = client.post(f"{FEEDS}/9/harvest", headers=SAME_ORIGIN)
    assert response.status_code == 303
    run.assert_called_once_with(9)


def test_single_harvest_never_bounds_with_max_pages(monkeypatch):
    """The real harvest must NOT pass max_pages: that advances the cursor past
    unfetched pages (permanent skip). Guards the documented trap."""
    monkeypatch.setattr(bookworm.FeedRegistry, "get_by_id", staticmethod(lambda feed_id: fake_feed(id=feed_id)))
    monkeypatch.setattr(bookworm, "setup_requests", lambda: None)
    captured = {}

    def _harvest_feed(feed, **kwargs):
        captured["kwargs"] = kwargs
        return {"feed": feed.provider_name, "records": 0}

    monkeypatch.setattr(bookworm.harvest, "harvest_feed", _harvest_feed)

    bookworm._run_single_harvest(9)
    assert "max_pages" not in captured["kwargs"]
    assert "dry_run" not in captured["kwargs"]


def test_harvest_rejects_concurrent_duplicate(client, monkeypatch):
    """A double-click must not launch two concurrent harvests of one feed."""
    monkeypatch.setattr(bookworm.FeedRegistry, "get_by_id", staticmethod(lambda feed_id: fake_feed(id=feed_id)))
    run = Mock()
    monkeypatch.setattr(bookworm, "_run_single_harvest", run)
    bookworm._harvesting.add(9)  # pretend one is already in flight

    response = client.post(f"{FEEDS}/9/harvest", headers=SAME_ORIGIN)
    assert response.status_code == 303
    assert "already running" in _flash(response)
    run.assert_not_called()  # no second harvest scheduled


def test_single_harvest_clears_inflight_guard(monkeypatch):
    """The in-flight guard is released even when the harvest raises."""
    monkeypatch.setattr(bookworm.FeedRegistry, "get_by_id", staticmethod(lambda feed_id: fake_feed(id=feed_id)))
    monkeypatch.setattr(bookworm, "setup_requests", lambda: None)

    def _boom(feed, **kwargs):
        raise RuntimeError("provider down")

    monkeypatch.setattr(bookworm.harvest, "harvest_feed", _boom)
    bookworm._harvesting.add(9)
    bookworm._run_single_harvest(9)  # swallows the error
    assert 9 not in bookworm._harvesting


# --- set_feed_url race (TOCTOU) --------------------------------------------


@pytest.mark.asyncio
async def test_set_feed_url_translates_unique_violation(monkeypatch):
    """If a writer grabs the target URL between the check and the UPDATE, the
    UNIQUE violation surfaces as FeedUrlConflict, not an opaque 500."""
    # Pre-check sees no clash; the post-UPDATE re-check finds the racing row #42.
    calls = {"n": 0}

    async def _fetch_val(query, params=None):
        calls["n"] += 1
        return None if calls["n"] == 1 else 42

    async def _execute(query, params=None):
        raise UniqueViolation("duplicate key")

    monkeypatch.setattr(admin_mod.async_db, "fetch_val", _fetch_val)
    monkeypatch.setattr(admin_mod.async_db, "execute", _execute)

    with pytest.raises(FeedUrlConflict) as exc:
        await admin_mod.set_feed_url(1, "lenny", "https://taken/opds")
    assert exc.value.existing_id == 42


# --- per-feed stats join + aggregation -------------------------------------


def test_feed_run_stats_rollup_properties():
    stats = FeedRunStats(by_status={"pending": 4, "staged": 1, "created": 2, "modified": 1, "found": 1, "failed": 3})
    assert stats.staged == 5  # pending + staged
    assert stats.created == 4  # created + modified + found
    assert stats.failed == 3


def test_feed_run_stats_empty_defaults():
    stats = FeedRunStats()
    assert (stats.staged, stats.created, stats.failed, stats.total, stats.last_harvest, stats.last_error) == (0, 0, 0, 0, None, None)


@pytest.mark.asyncio
async def test_feed_run_stats_aggregates_rows(monkeypatch):
    """feed_run_stats groups status counts, picks the latest import_time, and the
    most recent failure's error -- the join the monitor page depends on."""
    t1, t2 = dt.datetime(2026, 9, 1), dt.datetime(2026, 9, 3)

    async def _fetch_all(query, params=None):
        if "'failed'" in query:
            return [{"batch_name": "lenny-opds", "error": "no-author"}]
        # batch_id is the min(b.id) per (name, status); the oldest batch of that name wins overall.
        return [
            {"batch_name": "lenny-opds", "batch_id": 42, "status": "pending", "n": 5, "last_import_time": t1},
            {"batch_name": "lenny-opds", "batch_id": 42, "status": "created", "n": 2, "last_import_time": t2},
            {"batch_name": "lenny-opds", "batch_id": 99, "status": "failed", "n": 1, "last_import_time": None},
        ]

    monkeypatch.setattr(admin_mod.async_db, "fetch_all", _fetch_all)

    out = await admin_mod.feed_run_stats(["lenny-opds"])
    stats = out["lenny-opds"]
    assert stats.by_status == {"pending": 5, "created": 2, "failed": 1}
    assert stats.total == 8
    assert stats.last_harvest == t2  # the newest import_time across statuses
    assert stats.last_error == "no-author"
    assert stats.batch_id == 42  # the oldest batch of the name


@pytest.mark.asyncio
async def test_reset_feed_clears_the_batch_and_flags_a_full_reimport(monkeypatch):
    """reset_feed empties the feed's batch, rewinds the cursor, and sets the one-shot flag -- in one statement."""
    captured = {}

    async def _fetch_val(query, params=None):
        captured["query"] = query
        captured["params"] = params
        return 1203

    monkeypatch.setattr(admin_mod.async_db, "fetch_val", _fetch_val)

    cleared = await admin_mod.reset_feed(fake_feed(id=3, provider_name="gutenberg"))
    assert cleared == 1203
    query, params = captured["query"], captured["params"]
    # The oldest batch of the feed's name; the batch row itself is kept (only its items are cleared).
    assert "SELECT id FROM import_batch WHERE name = %(batch_name)s ORDER BY id LIMIT 1" in query
    assert "DELETE FROM import_item WHERE batch_id IN (SELECT id FROM batch)" in query
    assert "DELETE FROM import_batch" not in query
    # Merged into data (``||``), so the connector config is kept.
    assert "last_updated = NULL, data = data || %(flag)s" in query
    assert (params["batch_name"], params["id"], params["flag"].obj) == ("gutenberg-opds", 3, {"force_full_reimport": True})


@pytest.mark.asyncio
async def test_feed_run_stats_empty_input_touches_no_db(monkeypatch):
    async def _boom(query, params=None):
        raise AssertionError("should not query for an empty batch list")

    monkeypatch.setattr(admin_mod.async_db, "fetch_all", _boom)
    assert await admin_mod.feed_run_stats([]) == {}
