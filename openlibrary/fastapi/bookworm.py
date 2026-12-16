"""Admin UI for the BookWorm feed registry (#14977).

A single ``pages`` router (``SitePageRoute``), gated for admins, serving the
monitor page (``GET /imports/feeds``) and the mutating POSTs that manage a feed:
register, activate/deactivate, edit the URL, move/clear the cursor, preview
(dry-run), trigger a single off-cron harvest, and force a full re-import. Each
mutation does its work and returns a 303 back to the monitor page with the
outcome in a flash banner, the way ``openlibrary/fastapi/tasks.py`` runs the
community-projects admin pages.

The page sits with the other ``/imports/*`` admin surfaces (``/imports/batches``);
``conf/generate_fastapi_routes`` lists these FastAPI routes so the gateway sends
``/imports/feeds*`` to FastAPI rather than web.py. The *gate* matches the
``/admin`` pages' gate -- membership of the ``admin`` usergroup.

Two safety rules this module enforces explicitly:

- **No secret ever surfaces.** A feed may name a config key holding its HTTP
  credentials (``username_from_config``); the UI shows only that key *name*. The
  credential is resolved from ``openlibrary.yml`` by the harvester at fetch time,
  is never stored on the row, and is never read or rendered here. See
  :attr:`FeedRegistry.auth_config_key`.
- **Every mutation is CSRF-guarded.** The auth cookie is ``SameSite=Lax`` (OL's
  baseline against forged cross-site POSTs); on top of that, :func:`require_same_origin`
  rejects any mutating request whose ``Origin``/``Referer`` is not this host.
"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated
from urllib.parse import quote, urlparse

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response

from openlibrary.bookworm import admin, harvest
from openlibrary.bookworm.registry import (
    CURSOR_CLIENT,
    CURSOR_MODIFIED_SINCE,
    STATUS_ACTIVE,
    STATUS_PENDING,
    FeedRegistry,
)
from openlibrary.core.imports import IMPORT_ITEM_STATUSES
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.fastapi.shared.utils import set_flash_cookie
from openlibrary.i18n import gettext as _
from openlibrary.i18n import ungettext
from openlibrary.plugins.upstream.utils import setup_requests

if TYPE_CHECKING:
    from openlibrary.core.shell.user import ShellUser

logger = logging.getLogger("openlibrary.fastapi.bookworm")

FEEDS_PATH = "/imports/feeds"

# How many pages a dry-run preview fetches. Bounded so the request returns
# quickly -- and, being a dry run, it never advances the cursor regardless.
PREVIEW_MAX_PAGES = 1

# Feed ids with an admin-triggered harvest in flight in this process, so a
# double-click cannot launch two concurrent harvests of the same feed.
_harvesting: set[int] = set()


# ---------------------------------------------------------------------------
# Gates: admin-only, and CSRF same-origin on mutations
# ---------------------------------------------------------------------------


def require_bookworm_admin(request: Request, user: CurrentUserDep) -> ShellUser:
    """Admin-only gate for every route on this router.

    A visitor is sent to log in and back; a logged-in non-admin gets a hard 403
    (never a soft hide). Mirrors ``tasks.require_project_manager``, but narrowed
    to the ``admin`` usergroup -- the same membership ``/admin`` pages require.
    """
    if user is None:
        raise HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": f"/account/login?redirect={quote(request.url.path)}"})
    if not user.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only administrators can manage the BookWorm feed registry")
    return user


def require_same_origin(request: Request) -> None:
    """Reject a cross-origin mutating request (CSRF guard, defense in depth).

    Browsers attach ``Origin`` (and usually ``Referer``) to form POSTs; we
    require one of them to match the request's own host. A request carrying
    neither -- which a same-origin browser form never is -- is refused too.
    This layers on top of the ``SameSite=Lax`` auth cookie, mirroring the
    same-origin referer check in ``fastapi/account.py``.
    """
    host = request.headers.get("host", "")
    source = request.headers.get("origin") or request.headers.get("referer")
    if not source:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Missing Origin/Referer")
    if urlparse(source).netloc != host:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-origin request refused")


CsrfGuard = Annotated[None, Depends(require_same_origin)]

pages = APIRouter(route_class=SitePageRoute, dependencies=[Depends(require_bookworm_admin)])


# ---------------------------------------------------------------------------
# Monitor page
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FeedView:
    """One feed row as the monitor template renders it (no secrets)."""

    id: int
    provider_name: str
    feed_type: str
    url: str
    status: str
    is_active: bool
    cursor: dt.datetime | None
    created: dt.datetime | None
    updated: dt.datetime | None
    id_strategy: str
    cursor_style: str
    auth_config_key: str | None
    force_full_reimport: bool
    stats: admin.FeedRunStats


async def _load_feed_views() -> list[FeedView]:
    """Every registered feed, joined to its per-feed run stats."""
    feeds = await run_in_threadpool(FeedRegistry.all)
    batch_by_feed = {feed.id: harvest.batch_name(feed) for feed in feeds}
    stats = await admin.feed_run_stats(list(batch_by_feed.values()))
    return [
        FeedView(
            id=feed.id,
            provider_name=feed.provider_name,
            feed_type=feed.feed_type,
            url=feed.url,
            status=feed.status,
            is_active=feed.is_active,
            cursor=feed.last_updated,
            created=feed.get("created"),
            updated=feed.get("updated"),
            id_strategy=feed.id_strategy,
            cursor_style=feed.cursor_style,
            auth_config_key=feed.auth_config_key,
            force_full_reimport=feed.force_full_reimport,
            stats=stats.get(batch_by_feed[feed.id], admin.FeedRunStats()),
        )
        for feed in feeds
    ]


@pages.get(FEEDS_PATH)
async def feeds_page() -> SitePage:
    """The admin monitor + manage page for every registered feed."""
    feeds = await _load_feed_views()
    body = render_jinja_template(
        "bookworm/feeds.html.jinja",
        nav={"path": FEEDS_PATH, "is_admin": True},
        feeds=feeds,
        statuses=IMPORT_ITEM_STATUSES,
        cursor_styles=[CURSOR_MODIFIED_SINCE, CURSOR_CLIENT],
        active_status=STATUS_ACTIVE,
        pending_status=STATUS_PENDING,
    )
    return SitePage(body, page=PageMeta(title=_("BookWorm Feed Registry"), cssfile="admin", robots="noindex"))


# ---------------------------------------------------------------------------
# Mutations
# ---------------------------------------------------------------------------


def _redirect_with_flash(flash_type: str, message: str) -> RedirectResponse:
    response = RedirectResponse(FEEDS_PATH, status_code=status.HTTP_303_SEE_OTHER)
    set_flash_cookie(response, flash_type, message)  # type: ignore[arg-type]
    return response


async def _get_feed_or_404(feed_id: int) -> FeedRegistry:
    feed = await run_in_threadpool(FeedRegistry.get_by_id, feed_id)
    if feed is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"no feed with id {feed_id}")
    return feed


@pages.post("/imports/feeds/register")
async def register_feed(
    _csrf: CsrfGuard,
    provider_name: Annotated[str, Form()],
    url: Annotated[str, Form()],
    feed_type: Annotated[str, Form()] = "opds",
    id_strategy: Annotated[str, Form()] = "isbn",
    cursor_style: Annotated[str, Form()] = CURSOR_CLIENT,
    username_from_config: Annotated[str, Form()] = "",
) -> Response:
    """Register a new feed (it starts ``pending``, so cron ignores it)."""
    provider_name = provider_name.strip()
    url = url.strip()
    if not provider_name or not url:
        return _redirect_with_flash("error", _("Provider name and URL are required."))
    if cursor_style not in (CURSOR_MODIFIED_SINCE, CURSOR_CLIENT):
        return _redirect_with_flash("error", _("Unknown cursor style %(style)s.") % {"style": cursor_style})

    # Only the NAME of the auth config key is stored; the credential itself is
    # resolved by the harvester from openlibrary.yml and never touched here.
    extra = {"username_from_config": username_from_config.strip()} if username_from_config.strip() else None

    existing = await run_in_threadpool(FeedRegistry.find, provider_name, url)
    feed = await run_in_threadpool(
        lambda: FeedRegistry.register(
            provider_name,
            url,
            feed_type=feed_type.strip() or "opds",
            id_strategy=id_strategy.strip() or "isbn",
            cursor_style=cursor_style,  # type: ignore[arg-type]
            data=extra,
        )
    )
    if feed is None:
        return _redirect_with_flash("error", _("Failed to register feed %(name)s.") % {"name": provider_name})
    if existing is not None:
        return _redirect_with_flash(
            "note",
            _("%(name)s is already registered at that URL (#%(id)s); its config was left unchanged.") % {"name": provider_name, "id": feed.id},
        )
    return _redirect_with_flash("note", _("Registered %(name)s (#%(id)s) as pending.") % {"name": provider_name, "id": feed.id})


@pages.post("/imports/feeds/{feed_id}/status")
async def set_feed_status(
    _csrf: CsrfGuard,
    feed_id: int,
    feed_status: Annotated[str, Form()],
) -> Response:
    """Activate or deactivate a feed (controls whether cron harvests it)."""
    if feed_status not in (STATUS_ACTIVE, STATUS_PENDING):
        return _redirect_with_flash("error", _("Unknown status %(status)s.") % {"status": feed_status})
    feed = await _get_feed_or_404(feed_id)
    await run_in_threadpool(FeedRegistry.set_status, feed_id, feed_status)
    if feed_status == STATUS_ACTIVE:
        return _redirect_with_flash("note", _("Activated %(name)s; scheduled runs will now harvest it.") % {"name": feed.provider_name})
    return _redirect_with_flash("note", _("Deactivated %(name)s; scheduled runs will skip it.") % {"name": feed.provider_name})


@pages.post("/imports/feeds/{feed_id}/url")
async def edit_feed_url(
    _csrf: CsrfGuard,
    feed_id: int,
    url: Annotated[str, Form()],
) -> Response:
    """Change a feed's URL *in place*, handling the stale-row gotcha.

    Re-registering would leave the old row live; this moves the row so the feed
    keeps its id and cursor. A URL already used by a sibling row is refused.
    """
    url = url.strip()
    if not url:
        return _redirect_with_flash("error", _("URL is required."))
    feed = await _get_feed_or_404(feed_id)
    if url == feed.url:
        return _redirect_with_flash("note", _("URL unchanged for %(name)s.") % {"name": feed.provider_name})
    try:
        await admin.set_feed_url(feed_id, feed.provider_name, url)
    except admin.FeedUrlConflict as conflict:
        return _redirect_with_flash(
            "error",
            _("Cannot move %(name)s to that URL: feed #%(id)s already uses it. Delete that row first.")
            % {"name": feed.provider_name, "id": conflict.existing_id},
        )
    return _redirect_with_flash("note", _("Updated the URL for %(name)s (cursor preserved).") % {"name": feed.provider_name})


@pages.post("/imports/feeds/{feed_id}/cursor")
async def edit_feed_cursor(
    _csrf: CsrfGuard,
    feed_id: int,
    cursor: Annotated[str, Form()] = "",
) -> Response:
    """Reseed a feed's cursor to a date, or clear it (empty → re-harvest all)."""
    feed = await _get_feed_or_404(feed_id)
    cursor = cursor.strip()
    if not cursor:
        await admin.set_feed_cursor(feed_id, None)
        return _redirect_with_flash("note", _("Cleared the cursor for %(name)s; its next run backfills from the start.") % {"name": feed.provider_name})
    try:
        parsed = dt.datetime.strptime(cursor, "%Y-%m-%d")
    except ValueError:
        return _redirect_with_flash("error", _("Cursor must be YYYY-MM-DD (or empty to clear)."))
    await admin.set_feed_cursor(feed_id, parsed)
    return _redirect_with_flash("note", _("Set the cursor for %(name)s to %(date)s.") % {"name": feed.provider_name, "date": parsed.date().isoformat()})


@pages.post("/imports/feeds/{feed_id}/reimport")
async def reimport_feed(
    _csrf: CsrfGuard,
    feed_id: int,
) -> Response:
    """Force a full re-import: clear the feed's batch and cursor, flag the next run.

    Distinct from clearing the cursor: that re-fetches from the start, but the
    unchanged-acquisitions gate still drops every record already in the catalog.
    This also empties the feed's import batch and sets
    :data:`~openlibrary.bookworm.registry.FORCE_FULL_REIMPORT`, so the next
    harvest re-stages every record and then clears the flag.
    """
    feed = await _get_feed_or_404(feed_id)
    cleared = await admin.reset_feed(feed)
    return _redirect_with_flash(
        "note",
        ungettext(
            "Cleared %(n)s record from %(name)s; its next harvest re-imports the whole feed.",
            "Cleared %(n)s records from %(name)s; its next harvest re-imports the whole feed.",
            cleared,
            n=cleared,
            name=feed.provider_name,
        ),
    )


@pages.post("/imports/feeds/{feed_id}/preview")
async def preview_feed(
    _csrf: CsrfGuard,
    feed_id: int,
) -> Response:
    """Dry-run the feed: fetch and parse one page, write nothing, hold the cursor."""
    feed = await _get_feed_or_404(feed_id)
    try:
        result = await run_in_threadpool(_run_preview, feed)
    except Exception as exc:
        logger.exception("preview failed for %s", feed.provider_name)
        return _redirect_with_flash("error", _("Preview failed for %(name)s: %(err)s") % {"name": feed.provider_name, "err": type(exc).__name__})
    n = result.get("records", 0)
    return _redirect_with_flash(
        "note",
        ungettext(
            "Preview of %(name)s: %(n)s record on the first page (nothing written, cursor unchanged).",
            "Preview of %(name)s: %(n)s records on the first page (nothing written, cursor unchanged).",
            n,
            name=feed.provider_name,
            n=n,
        ),
    )


@pages.post("/imports/feeds/{feed_id}/harvest")
async def trigger_feed_harvest(
    _csrf: CsrfGuard,
    feed_id: int,
    background: BackgroundTasks,
) -> Response:
    """Trigger one real harvest of a single feed, off the cron schedule.

    Run in the background rather than inline: a real harvest (never bounded by
    ``max_pages`` -- that trap advances the cursor past unfetched pages) can be a
    full backfill of tens of thousands of records. The outcome shows up in the
    feed's run stats on the next page load.
    """
    feed = await _get_feed_or_404(feed_id)
    # Guard against a double-click launching two concurrent harvests of the same
    # feed: staging is idempotent, but two runs would race the final cursor
    # advance (one can advance to `now` mid-crawl, skipping the other's pages).
    # In-process only -- it does not coordinate with the cron or another worker,
    # which the "off-cron, one feed" use case does not require.
    if feed_id in _harvesting:
        return _redirect_with_flash("note", _("A harvest of %(name)s is already running; refresh to see its run stats.") % {"name": feed.provider_name})
    _harvesting.add(feed_id)
    background.add_task(_run_single_harvest, feed_id)
    return _redirect_with_flash(
        "note",
        _("Started a harvest of %(name)s in the background; refresh to see its run stats.") % {"name": feed.provider_name},
    )


def _run_preview(feed: FeedRegistry) -> dict:
    """Blocking dry-run of one page. Writes nothing; cursor untouched."""
    setup_requests()
    return harvest.harvest_feed(feed, max_pages=PREVIEW_MAX_PAGES, dry_run=True)


def _run_single_harvest(feed_id: int) -> None:
    """Background: one real harvest pass of a single feed (no max_pages)."""
    try:
        setup_requests()
        feed = FeedRegistry.get_by_id(feed_id)
        if feed is None:
            logger.error("background harvest: no feed with id %d", feed_id)
            return
        result = harvest.harvest_feed(feed)
        logger.info("admin-triggered harvest of %s complete: %s", feed.provider_name, result)
    except Exception:
        logger.exception("admin-triggered harvest failed for feed id %d", feed_id)
    finally:
        _harvesting.discard(feed_id)
