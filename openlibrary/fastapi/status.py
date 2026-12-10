"""FastAPI router for server-status endpoints (testing environment, etc.).

The testing-environment endpoints expose the same data that powers the
/status deploy table, so developers can query it via JSON without a browser.

``/status/testing/stream`` serves the same snapshot as Server-Sent Events,
cached in ``async_cache``: one fleet-wide compute per _SNAPSHOT_TTL_SECONDS.
Every mutation invalidates it and publishes on a Valkey channel, so every
stream reads the new snapshot at once instead of on its next tick.
"""

import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.concurrency import run_in_threadpool
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from redis.exceptions import RedisError

from openlibrary.accounts import get_current_user
from openlibrary.core import async_cache, cache
from openlibrary.core.env import get_ol_env
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.auth import AuthenticatedUser, require_maintainer
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.plugins.openlibrary import status as status_module
from openlibrary.plugins.openlibrary.status import (
    TestingStatus,
    add_prs,
    compute_testing_status,
    deploy_testing_status,
    pull_latest_prs,
    remove_testing_prs,
    restore_prs,
    set_prs_active,
    status_page_values,
)
from openlibrary.settings import get_settings
from openlibrary.solr.utils import SOLR_UPDATER_STATUS_KEY
from openlibrary.utils.async_utils import cache_per_event_loop

logger = logging.getLogger("openlibrary.fastapi.status")

router = APIRouter(
    tags=["status"],
    dependencies=[Depends(require_maintainer)],
    include_in_schema=get_ol_env().LOCAL_DEV,
)
pages = APIRouter(route_class=SitePageRoute)
public_router = APIRouter(tags=["status"])

_STREAM_TICK_SECONDS = 1.0  # per-tab tick; normally a cache hit, no upstream I/O
_SNAPSHOT_TTL_SECONDS = 5.0  # fleet-wide: at most one upstream compute per window
_SNAPSHOT_KEY = "status.testing.snapshot"
_SNAPSHOT_VERSION_KEY = "status.testing.snapshot.version"
_COMPUTE_LOCK_SECONDS = 30  # longer than a compute takes; a crashed holder frees the lock after this
_MISSING = object()  # a cached None is a hit
_CHANGED_CHANNEL = "status.testing.changed"


async def _current_status() -> dict[str, Any] | None:
    """The panel snapshot, computed at most once per _SNAPSHOT_TTL_SECONDS across every process.

    None (no state file) is cached like any other value, so a stateless
    instance with N tabs makes zero Jenkins calls.
    """
    # The version is part of the key, so a compute that raced an invalidation writes a key nobody reads.
    version = await async_cache.cache.get(_SNAPSHOT_VERSION_KEY, default=0)
    key = f"{_SNAPSHOT_KEY}:{version}"
    if (snapshot := await async_cache.cache.get(key, default=_MISSING)) is not _MISSING:
        return snapshot
    async with async_cache.cache.lock(f"{key}:lock", expire=_COMPUTE_LOCK_SECONDS, check_interval=0.2):
        # Whoever held the lock before us has usually just set it.
        return await async_cache.cache.get_or_set(key, compute_testing_status, expire=_SNAPSHOT_TTL_SECONDS)


async def _invalidate_cached_snapshot() -> None:
    """After a mutation: recompute the snapshot, then wake every stream to send it."""
    await async_cache.cache.incr(_SNAPSHOT_VERSION_KEY)
    try:
        # Computed before the publish, so the woken streams read it from the cache instead of queueing on the compute lock.
        await _current_status()
    except Exception:
        logger.warning("Could not recompute the status snapshot; streams will compute it", exc_info=True)
    if valkey := _valkey():
        try:
            await valkey.publish(_CHANGED_CHANNEL, "")
        except RedisError:
            logger.warning("Could not publish a status change; streams will see it on their next tick", exc_info=True)


@cache_per_event_loop
def _valkey() -> Redis | None:
    """A client for the change channel, or None when ``async_cache_url`` isn't Valkey."""
    url = get_settings().async_cache_url
    return Redis.from_url(url, socket_connect_timeout=0.25, socket_timeout=1) if async_cache.is_redis_url(url) else None


async def _wakeups() -> AsyncGenerator[None]:
    """Yields at once, then whenever a change is published, or after _STREAM_TICK_SECONDS at most.

    The tick still catches what nobody publishes: Jenkins deploy progress and changes on GitHub.
    """
    if (valkey := _valkey()) is None:
        while True:
            yield
            await asyncio.sleep(_STREAM_TICK_SECONDS)
    async with valkey.pubsub(ignore_subscribe_messages=True) as pubsub:
        while True:
            yield
            try:
                if not pubsub.subscribed:
                    await pubsub.subscribe(_CHANGED_CHANNEL)
                await pubsub.get_message(timeout=_STREAM_TICK_SECONDS)
            except RedisError:
                logger.warning("Status change channel unavailable; ticking instead", exc_info=True)
                await asyncio.sleep(_STREAM_TICK_SECONDS)


class ServerStatus(BaseModel):
    software_version: str | None = Field(None, description="Full git SHA this process is running")
    python_version: str | None = None
    host: str | None = Field(None, description="Hostname, which is the pod name on Kubernetes")
    start_time: datetime | None = Field(None, description="When this process started")


@public_router.get("/status.json", response_model=ServerStatus)
async def server_status() -> ServerStatus:
    """Which build this process runs, so a deploy can poll until the new SHA is live."""
    info = status_module.status_info
    return ServerStatus(
        software_version=info.get("Software version"),
        python_version=info.get("Python version"),
        host=info.get("Host"),
        start_time=info.get("Start time"),
    )


SEARCH_BEHIND_AFTER = timedelta(hours=1)
SEARCH_STALLED_AFTER = timedelta(minutes=10)


class SearchStatus(BaseModel):
    state: Literal["ok", "behind", "stalled", "unknown"] = Field(
        description="ok: search is under an hour behind; behind: an hour or more; stalled: the Solr updater hasn't saved progress for 10 minutes; "
        "unknown: no progress saved yet"
    )
    up_to_date_through: datetime | None = Field(default=None, description="Every edit made before this time is in search")
    lag_seconds: int | None = Field(default=None, description="How long ago up_to_date_through was")
    transactions_left: int | None = Field(default=None, description="Saved edits the Solr updater hasn't indexed yet")
    updater_last_seen: datetime | None = Field(default=None, description="When the Solr updater last saved its progress")
    catch_up_at: datetime | None = Field(
        default=None, description="When search should catch up, at the pace its backlog shrank over the last 15 minutes. Only while behind and catching up"
    )


# Plain def: the memcache client is sync, so the route runs in the threadpool.
@public_router.get("/search/status.json", response_model=SearchStatus)
def search_status() -> SearchStatus:
    """How up to date search is, from the progress the Solr updater saves to memcache after each batch."""
    progress = cache.get_memcache().get(SOLR_UPDATER_STATUS_KEY)
    if not progress or not progress.get("indexed_through"):
        return SearchStatus(state="unknown")
    now = datetime.now(UTC)
    up_to_date_through = datetime.fromisoformat(progress["indexed_through"])
    updater_last_seen = datetime.fromisoformat(progress["updated_at"])
    lag = now - up_to_date_through
    state: Literal["ok", "behind", "stalled"]
    if now - updater_last_seen > SEARCH_STALLED_AFTER:
        state = "stalled"
    elif lag >= SEARCH_BEHIND_AFTER:
        state = "behind"
    else:
        state = "ok"
    transactions_left = progress["latest_transaction"] - progress["transaction"]
    catch_up_at = None
    if state == "behind" and (shrink_rate := progress.get("backlog_shrink_rate")) and shrink_rate > 0:
        catch_up_at = updater_last_seen + timedelta(seconds=transactions_left / shrink_rate)
    return SearchStatus(
        state=state,
        up_to_date_through=up_to_date_through,
        lag_seconds=int(lag.total_seconds()),
        transactions_left=transactions_left,
        updater_last_seen=updater_last_seen,
        catch_up_at=catch_up_at,
    )


class PRsRequest(BaseModel):
    prs: list[Annotated[int, Field(ge=1000)]] = Field(min_length=1)


class ActivePRsRequest(PRsRequest):
    active: bool


@router.get("/status/testing.json", response_model=TestingStatus)
async def testing_status() -> dict[str, Any]:
    """Return the testing environment status backing the /status deploy table."""
    result = await _current_status()
    if result is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No testing state file found")
    return result


async def _stream_events() -> AsyncIterator[ServerSentEvent]:
    """The stream body: the current snapshot first, then each change.

    Split from the endpoint so tests can bound the stream. Frames only
    changed payloads, so the event rate is the change rate; a failed tick
    is logged and skipped, so the stream itself never dies.
    """
    last_sent: dict[str, Any] | None = None
    async with aclosing(_wakeups()) as wakeups:
        async for _ in wakeups:
            try:
                if (payload := await _current_status()) is not None and payload != last_sent:
                    last_sent = payload
                    yield ServerSentEvent(data=payload, event="status")
            except Exception:
                logger.warning("Status stream tick failed; retrying next tick", exc_info=True)


@router.get("/status/testing/stream", response_class=EventSourceResponse)
async def testing_status_stream() -> AsyncIterator[ServerSentEvent]:
    """Stream testing-environment snapshots as Server-Sent Events."""
    async for event in _stream_events():
        yield event


@router.post("/status/add")
async def add_prs_endpoint(user: Annotated[AuthenticatedUser, Depends(require_maintainer)], data: PRsRequest) -> dict[str, Any]:
    """Add PRs to the testing set."""
    result = await add_prs(data.prs, user.username)
    await _invalidate_cached_snapshot()
    return result


@router.post("/status/remove")
async def remove_prs(data: PRsRequest) -> dict[str, Any]:
    """Remove PRs from the testing environment state."""
    result = await run_in_threadpool(remove_testing_prs, data.prs)
    await _invalidate_cached_snapshot()
    return result


@router.post("/status/restore")
async def restore_status(data: PRsRequest) -> dict[str, Any]:
    """Restore PRs with staged removals."""
    result = await run_in_threadpool(restore_prs, data.prs)
    await _invalidate_cached_snapshot()
    return result


@router.post("/status/pull-latest")
async def pull_latest(data: PRsRequest) -> dict[str, bool]:
    """Stage the latest GitHub commit for PRs in the testing set."""
    result = await pull_latest_prs(data.prs)
    await _invalidate_cached_snapshot()
    return result


@router.patch("/status/testing/prs")
async def set_prs_active_endpoint(data: ActivePRsRequest) -> dict[str, Any]:
    """Stage PRs to be enabled or disabled on the next testing deploy."""
    result = await run_in_threadpool(set_prs_active, data.prs, data.active)
    await _invalidate_cached_snapshot()
    return result


@router.post("/status/refresh")
async def refresh_status() -> dict[str, bool]:
    """Refresh testing-environment data from GitHub on the next read."""
    await _invalidate_cached_snapshot()
    return {"ok": True}


@router.post("/status/deploy")
async def deploy_status() -> dict[str, bool | str]:
    """Deploy the staged testing-environment changes."""
    result = await deploy_testing_status()
    await _invalidate_cached_snapshot()
    return result


@pages.get("/status")
def status_page(user: CurrentUserDep) -> SitePage:
    """Server status, plus the testing-environment panel for maintainers. Sync: it reads files and infobase."""
    # The shell's user has no maintainer flag, so only logged-in visitors pay for this second lookup.
    full_user = get_current_user() if user else None
    values = status_page_values(is_maintainer=bool(full_user and full_user.is_maintainer()))
    body = render_jinja_template("status.html.jinja", search=search_status(), local_dev=get_ol_env().LOCAL_DEV, **values)
    return SitePage(body, page=PageMeta(title=_("Open Library server status"), cssfile="status"))
