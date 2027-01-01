"""BookWorm feed harvesting (#12844).

Fetch a registered feed, parse its publications into Open Library import records
(carrying ``acquisitions[]``), and submit them to OL's existing ``import_item``
queue via :class:`~openlibrary.core.imports.Batch`. ImportBot (manage-imports)
then loads them, and the catalog writes the acquisitions.

:func:`harvest_feed` dispatches on how the feed lets us fetch only what changed:

- **Native** (:func:`_harvest_native`) — the feed filters server-side via
  ``?modified_since=<cursor>`` (Gutenberg, Lenny). Fetch, parse, submit, advance
  the cursor to the run time.
- **Fallback** (:func:`_harvest_by_full_crawl`) — the feed has no such param
  (currently only BWB), so crawl it in full and filter by each publication's
  ``modified`` timestamp on our side. Strictly worse; meant to be deleted once
  every feed supports ``modified_since``.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import time
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Any

import httpx2

from infogami import config
from openlibrary.bookworm import opds
from openlibrary.bookworm.adapters.bookdash import BookdashAdapter
from openlibrary.bookworm.registry import FEED_TYPE_OPDS, FeedRegistry
from openlibrary.core.acquisitions import Acquisition
from openlibrary.core.imports import Batch

if TYPE_CHECKING:
    from openlibrary.bookworm.adapters import SourceAdapter

logger = logging.getLogger("openlibrary.bookworm.harvest")


class SuspectFeedPage(Exception):
    """A page that claims to hold records but served none.

    Not a transport error -- the response is HTTP 200 and well-formed -- so
    nothing below would notice. Raised so :func:`harvest_all` reports the feed
    as failed and, critically, the cursor is NOT advanced.

    Real incident this guards against (ArchiveLabs/lenny#208): Lenny builds its
    OPDS feed by querying Open Library's own search API, and when that is
    unreachable *from Lenny* the feed falls back to an empty catalog and returns
    0 publications at HTTP 200. During the 2026-09-04 OL outage a library
    holding 96 items served ``numberOfItems: 0``. A harvester that trusts that
    advances its cursor past the window and never revisits it -- silent,
    permanent data loss with a green exit code.

    Any feed assembled from another service can fail this way, so the check is
    not Lenny-specific.
    """


SUBMIT_BATCH_SIZE = 1000
"""Flush staged records to ``import_item`` every N records rather than at the end.

A backfill from the beginning is ~78k publications for Gutenberg. Accumulating
all of them before a single ``_submit`` meant holding the whole feed in memory,
then one ``WHERE ia_id IN (...)`` dedupe query and one ``multiple_insert`` of
that size. Flushing as we page bounds both.

Safe to flush mid-crawl because the cursor only advances after the whole feed
succeeds: a failure partway through re-fetches from the same cursor next run and
re-submits, where ``Batch.add_items`` drops what is already present.
"""

REQUEST_TIMEOUT = 60
EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)

USER_AGENT = "OpenLibraryBot/1.0 (+https://openlibrary.org; openlibrary@archive.org)"
"""Identify ourselves to providers.

Two reasons this is not the HTTPX default. Cloudflare (in front of Better World
Books) commonly blocks ``python-requests/x.y.z``, and a provider that wants to
allowlist our crawler needs a stable name and a contact address to allowlist it
*by*. Note the BWB 403 has not been traced to the User-Agent specifically --
see the FEEDS table in cli.py for what was actually confirmed.
"""


MAX_RETRIES = 3
RETRY_BACKOFF = 1.0
RETRY_STATUSES = (429, 500, 502, 503, 504)
_RETRYABLE_ERRORS = (httpx2.ConnectError, httpx2.ConnectTimeout, httpx2.ReadError, httpx2.ReadTimeout, httpx2.ProtocolError)


def _retry_delay(response: httpx2.Response | None, attempt: int) -> float:
    """urllib3's backoff schedule: 0 before the first retry, then RETRY_BACKOFF * 2**attempt."""
    if response is not None and (retry_after := response.headers.get("Retry-After")):
        try:
            return max(0.0, float(retry_after))
        except ValueError:
            try:
                return max(0.0, (parsedate_to_datetime(retry_after) - dt.datetime.now(dt.UTC)).total_seconds())
            except TypeError, ValueError:
                pass
    return 0.0 if attempt == 0 else RETRY_BACKOFF * (2**attempt)


class _RetryTransport(httpx2.BaseTransport):
    """GET-only retries for transient connection/read errors and RETRY_STATUSES."""

    def __init__(self, transport: httpx2.BaseTransport):
        self.transport = transport

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        for attempt in range(MAX_RETRIES + 1):
            try:
                response = self.transport.handle_request(request)
                response.read()
            except _RETRYABLE_ERRORS:
                if request.method != "GET" or attempt == MAX_RETRIES:
                    raise
                if delay := _retry_delay(None, attempt):
                    time.sleep(delay)
                continue
            if request.method != "GET" or attempt == MAX_RETRIES or response.status_code not in RETRY_STATUSES:
                return response
            delay = _retry_delay(response, attempt)
            response.close()
            if delay:
                time.sleep(delay)
        raise AssertionError("unreachable")  # pragma: no cover


def build_session() -> httpx2.Client:
    """A client that identifies itself to providers and rides out blips.

    Proxying is deliberately NOT configured here. ``setup_requests()`` exports
    ``http_proxy``/``no_proxy_addresses`` from ``openlibrary.yml`` into the
    environment (the pattern coverstore, add_book and affiliate_server all use),
    and ``httpx2`` reads the environment itself with ``trust_env=True``. So this
    works whether the proxy comes from the config file or is already set in the
    container env, and there is one place that knows how OL expresses proxy
    settings.

    One client is reused across all feeds, so its underlying HTTPTransport pool
    is shared; ``_session_for`` scopes Basic auth to the current feed.
    """
    return httpx2.Client(
        headers={"User-Agent": USER_AGENT},
        transport=_RetryTransport(httpx2.HTTPTransport()),
        follow_redirects=True,
        max_redirects=30,
    )


def _resolve_auth(feed: FeedRegistry) -> tuple[str, str] | None:
    """The HTTP Basic credentials for a feed, or None if it needs none.

    The ``feed_registry`` row stores only the NAME of the config key
    (``data.auth.username_from_config``), never the secret -- the API key lives
    solely in ``olsystem``'s ``openlibrary.yml``. We read it by that name at
    harvest time and return ``(key, "")``: Standard Ebooks (the first and only
    authenticated feed today) uses the key as the username with a blank
    password, matching ``scripts/import_standard_ebooks.py``.

    For local runs without olsystem, the key may instead be supplied in the
    environment as ``OL_<KEY_NAME>`` (e.g. ``OL_STANDARD_EBOOKS_KEY``); the
    config value wins when both are set. Prod uses the config path exclusively.

    Fails CLOSED. A feed configured for auth whose key is unset raises, so the
    feed is reported failed and its cursor holds, rather than fetching
    unauthenticated and either 401-ing or advancing the cursor over a degraded
    response. The message names the config key (so ops can fix it) and never the
    value.
    """
    auth = (feed.data or {}).get("auth")
    if not auth:
        return None
    if (scheme := auth.get("scheme")) != "http_basic":
        raise ValueError(f"{feed.provider_name}: unsupported auth scheme {scheme!r}")
    key_name = auth.get("username_from_config")
    secret = None
    if key_name:
        secret = config.get(key_name) or os.environ.get(f"OL_{key_name.upper()}")
    if not secret:
        raise ValueError(f"{feed.provider_name}: auth configured but config key {key_name!r} is unset; refusing to harvest unauthenticated")
    return (secret, "")


def _session_for(feed: FeedRegistry, session: httpx2.Client | None) -> httpx2.Client:
    """Build or reuse a session, scoping its auth to THIS feed.

    ``harvest_all`` hands one session to every feed in turn, so the auth is set
    for an authenticated feed and explicitly CLEARED (``None``) for every other
    feed -- otherwise a prior feed's API key would ride along on the next feed's
    request to a different, third-party host. Always assigning (rather than only
    setting when present) is what makes the shared-session path safe.
    """
    session = session or build_session()
    session.auth = _resolve_auth(feed)  # (secret, "") for an authed feed, else None
    return session


def _as_utc(value: dt.datetime | str | None) -> dt.datetime | None:
    if not value:
        return None
    parsed = dt.datetime.fromisoformat(value) if isinstance(value, str) else value
    return parsed.replace(tzinfo=dt.UTC) if parsed.tzinfo is None else parsed.astimezone(dt.UTC)


def iter_pages(start_url: str, session: httpx2.Client, max_pages: int | None = None, state: dict | None = None):
    """Yield OPDS pages, following ``rel=next``.

    Stopping early -- a pagination loop, or the ``max_pages`` cap -- is
    indistinguishable from reaching the end of the feed, and the caller advances
    the cursor either way. So record it in ``state`` when it happens: a
    truncated crawl that silently advances the cursor skips every page it never
    fetched, permanently.
    """
    url: str | None = start_url
    seen: set[str] = set()
    page_num = 0
    while url:
        if url in seen:
            logger.warning("pagination loop at %s; stopping (cursor will advance past unfetched pages)", url)
            if state is not None:
                state["truncated"] = True
            return
        seen.add(url)
        page_num += 1
        if max_pages is not None and page_num > max_pages:
            if state is not None:
                state["truncated"] = True
            return
        page = _fetch_page(session, url)
        yield page
        url = next(
            (link["href"] for link in (page.get("links") or []) if opds.link_has_rel(link, "next") and link.get("href")),
            None,
        )


def _fetch_page(session: httpx2.Client, url: str) -> dict:
    """Fetch one page, retrying an implausible response in-tick.

    Transport failures (504, connection reset) are already retried with backoff
    by the session transport. A feed that answers HTTP 200 with an empty catalogue
    is invisible to that, so without this it would wait a whole harvest interval
    -- and it is the MORE likely failure of the two: it is what a provider does
    when the service it builds its feed from is briefly unreachable, which is a
    blip measured in seconds. Waiting an hour just widens the gap it left.

    Same budget and backoff shape as the transport retries, so the two failure
    modes recover symmetrically. Exhausting them still raises, so the feed is
    reported failed and the cursor holds.
    """
    attempts = MAX_RETRIES + 1
    for attempt in range(1, attempts + 1):
        resp = session.get(url, timeout=REQUEST_TIMEOUT, headers={"Accept": "application/opds+json"})
        resp.raise_for_status()
        page = resp.json()
        try:
            _check_page_is_credible(page, url)
            return page
        except SuspectFeedPage:
            if attempt == attempts:
                raise
            delay = RETRY_BACKOFF * (2 ** (attempt - 1))
            logger.warning("implausible page from %s (attempt %d/%d); retrying in %.1fs", url, attempt, attempts, delay)
            time.sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover


def _check_page_is_credible(page: dict, url: str) -> None:
    """Reject a page that contradicts itself by serving no records.

    Two signatures, both meaning "the feed says it has content but gave us
    none":

    * zero publications alongside a ``rel=next`` link -- an empty collection has
      no next page;
    * zero publications while ``metadata.numberOfItems`` is greater than zero.

    A genuinely empty feed (nothing new since the cursor) has neither, so this
    does not fire on the normal caught-up case.
    """
    publications = page.get("publications")
    if publications:
        return

    has_next = any(opds.link_has_rel(link, "next") for link in (page.get("links") or []))
    if has_next:
        raise SuspectFeedPage(f"{url}: 0 publications but a rel=next link; treating as a failed fetch")
    if claimed := (page.get("metadata") or {}).get("numberOfItems") or 0:
        raise SuspectFeedPage(f"{url}: 0 publications but metadata.numberOfItems={claimed}; treating as a failed fetch")


def _parse_publication(raw: dict, feed: opds.Feed, provider_name: str) -> tuple[dict[str, Any] | None, dt.datetime | None]:
    """Parse one OPDS publication into (import record | None, modified timestamp).

    Isolated so a single malformed publication (bad timestamp, link missing
    ``href``, non-dict entry) is skipped rather than aborting the whole feed —
    which would leave the cursor un-advanced and re-poison every later run.
    """
    try:
        pub = opds.Publication(**raw)
        return opds.to_import_record(pub, feed), _as_utc(pub.modified)
    except Exception:
        logger.exception("skipping malformed publication in %s", provider_name)
        return None, None


class OpdsAdapter:
    """The adapter for OPDS 2.0 feeds — the original harvest path (#12844).

    Pages the feed following ``rel=next`` and parses each publication with
    :mod:`openlibrary.bookworm.opds`, yielding ``(import_record, modified)`` like
    any other :class:`~openlibrary.bookworm.adapters.SourceAdapter`. The start URL
    depends on the cursor style: a ``modified_since`` feed is fetched pre-filtered
    from ``feed.request_url(since)``; a full-crawl feed is fetched whole from
    ``feed.url`` and filtered by the harvester. Everything OPDS-specific — the
    ``rel=next`` paging, the credible-page check — stays in ``iter_pages`` behind
    this adapter, so the harvester downstream is format-agnostic.

    A publication that fails to parse is skipped (not yielded) rather than
    surfaced as ``None``, so the harvester's cursor logic never advances past a
    record that was never staged.
    """

    def iter_records(
        self,
        feed: FeedRegistry,
        *,
        since: dt.datetime,
        session: httpx2.Client,
        max_pages: int | None = None,
        state: dict | None = None,
    ):
        parser_feed = feed.to_feed()
        start_url = feed.request_url(since) if feed.supports_modified_since else feed.url
        for page in iter_pages(start_url, session, max_pages=max_pages, state=state):
            for raw in page.get("publications") or []:
                record, modified = _parse_publication(raw, parser_feed, feed.provider_name)
                if record:
                    yield record, modified


NON_OPDS_ADAPTERS: dict[str, type[SourceAdapter]] = {
    "bookdash": BookdashAdapter,
}
"""Non-OPDS source adapters, keyed by ``feed_type``.

OPDS is the default and is handled by :class:`OpdsAdapter` rather than listed
here. To add a new non-OPDS source: write an adapter under
``openlibrary/bookworm/adapters/``, add it to this map, and register a feed with
the matching ``feed_type`` (see the README's "adding a non-OPDS source").
"""


def get_adapter(feed: FeedRegistry) -> SourceAdapter:
    """The source adapter for a feed, dispatched on its ``feed_type``.

    ``opds`` (the default, and any legacy row with no ``feed_type``) maps to
    :class:`OpdsAdapter`; every other value names an entry in
    :data:`NON_OPDS_ADAPTERS`. An unknown ``feed_type`` raises rather than
    silently harvesting nothing.
    """
    feed_type = feed.feed_type or FEED_TYPE_OPDS
    if feed_type == FEED_TYPE_OPDS:
        return OpdsAdapter()
    if adapter_cls := NON_OPDS_ADAPTERS.get(feed_type):
        return adapter_cls()
    raise ValueError(f"no adapter for feed_type {feed_type!r}; known non-OPDS feed types: {sorted(NON_OPDS_ADAPTERS)}")


def _merge_counts(into: dict[str, int], counts: dict[str, int]) -> None:
    for key, value in (counts or {}).items():
        into[key] = into.get(key, 0) + value


def _describe(counts: dict[str, int]) -> str:
    return ", ".join(f"{value} {key}" for key, value in counts.items() if value) or "nothing staged"


def batch_name(feed: FeedRegistry) -> str:
    """One stable batch per feed: ``{provider_name}-opds`` (OPDS) or
    ``{provider_name}-feed`` (a non-OPDS source).

    The ``-opds`` suffix is kept for OPDS feeds so existing batches
    (``lenny-opds``, ``project_gutenberg-opds``) are unchanged; a non-OPDS feed
    gets ``-feed`` so its batch name does not falsely claim to be OPDS. The suffix
    is only a stable namespace — nothing parses it.

    Deliberately NOT date-scoped, unlike ``bwb_opds_imports`` and the other
    importers. That convention exists because those importers are append-only --
    a new row per import event -- so the date is the only way to ask what a given
    run brought in. A feed re-offering a record updates the existing
    ``import_item`` row rather than adding one, so a date would segment nothing
    and would fragment the per-feed view instead.

    Size is therefore bounded by the feed's corpus, not by how long we have been
    running, and ``import_item.batch_id`` is indexed. "What did this feed do
    recently" is ``import_time``, which is per record and more precise than a
    batch date.

    The name is derived rather than stored on the registry row: derivation needs
    no migration and cannot drift from the feed it names.
    """
    suffix = "opds" if (feed.feed_type or FEED_TYPE_OPDS) == FEED_TYPE_OPDS else "feed"
    return f"{feed.provider_name}-{suffix}"


def _drop_unchanged(feed: FeedRegistry, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop records whose stored acquisitions already match what we parsed.

    The feed's own ``modified`` is the first gate, but it is a third party's
    claim: a provider that re-publishes or reindexes its catalogue can bump every
    timestamp without changing anything. Without a second gate that would
    re-queue the corpus -- the firehose behaviour that previously overwhelmed the
    database.

    Compares against the acquisitions table rather than ``import_item.data``,
    which :meth:`ImportItem.set_status` clears once a row completes and so cannot
    answer this for exactly the records that have been around longest.

    Compares the WHOLE acquisition set, in the same shape
    ``add_book._save_acquisitions`` stores -- ``{"acquisitions": [...]}`` -- so a
    change to any link is detected and none has to be guessed at.

    Raises rather than failing open: returning every record on a read error
    would reset every previously-imported record to ``pending``, so a DB blip
    would become a mass re-queue. Propagating leaves the cursor un-advanced and
    the next run simply retries.
    """
    comparable = {rec["acquisitions"][0]["local_id"]: rec for rec in records if rec.get("acquisitions")}
    if not comparable:
        return records

    stored = Acquisition.find_many(feed.provider_name, list(comparable))

    kept = []
    for rec in records:
        acquisitions = rec.get("acquisitions")
        if not acquisitions:
            # Nothing durable to compare against; gate 1 is the only filter.
            kept.append(rec)
            continue
        previous = stored.get(acquisitions[0]["local_id"])
        incoming = {"acquisitions": [acq.get("data") or {} for acq in acquisitions]}
        if previous is None or previous.get("data") != incoming:
            kept.append(rec)
    if dropped := len(records) - len(kept):
        logger.info("%s: %d record(s) unchanged since last import, not re-queued", feed.provider_name, dropped)
    return kept


def _warn_on_duplicate_ids(feed: FeedRegistry, records: list[dict[str, Any]]) -> None:
    """Surface two publications in one harvest claiming the same id.

    A provider can mis-assign ids: Lenny derives ``lenny_id`` positionally by
    zipping two separately-filtered queries, so if those lists ever diverge every
    publication after the divergence inherits the next book's id -- wrong ``self``
    link, wrong borrow href. Verified sound today, but it is a provider-side
    invariant we cannot check, and the consequence is a patron borrowing the
    wrong book.

    We cannot detect a shift (the ids stay unique, they are just attached to the
    wrong publications), but a collision is detectable and would otherwise be
    silent: ``import_item`` is UNIQUE on ``(batch_id, ia_id)``, so the second
    record is dropped by the insert's conflict fallback while the run still
    reports it as added.
    """
    seen: dict[str, str] = {}
    for rec in records:
        ia_id = rec["source_records"][0]
        title = rec.get("title") or "?"
        if (previous := seen.get(ia_id)) is not None:
            logger.error(
                "%s: two publications claim id %s (%r and %r) -- the provider may be mis-assigning ids; one will be dropped",
                feed.provider_name,
                ia_id,
                previous,
                title,
            )
        seen[ia_id] = title


def _submit(feed: FeedRegistry, records: list[dict[str, Any]]) -> dict[str, int]:
    """Queue harvested records into ``import_item`` for ImportBot to load.

    Uses ``add_or_refresh_items`` rather than ``add_items``: a feed is a change
    stream, so a record it re-offers carries an update -- a Better World Books
    price, say -- and ``add_items`` would drop it because the ``ia_id`` already
    exists. Unchanged records are still left alone, so this does not re-queue a
    corpus.

    Only records whose row has reached a terminal status get refreshed; a queued
    row is left for the worker that may already be holding it, and is picked up
    on a later run once it has completed. See
    :attr:`Batch.REFRESHABLE_STATUSES`.
    """
    if not records:
        return {}
    _warn_on_duplicate_ids(feed, records)
    kept = _drop_unchanged(feed, records)
    # Report what the durable gate dropped as "unchanged" too, so a run where
    # nothing changed says so rather than reporting silence.
    dropped = {"unchanged": len(records) - len(kept)}
    if not kept:
        return dropped
    name = batch_name(feed)
    batch = Batch.find(name) or Batch.new(name)
    counts = batch.add_or_refresh_items([{"ia_id": rec["source_records"][0], "data": rec} for rec in kept])
    counts["unchanged"] = counts.get("unchanged", 0) + dropped["unchanged"]
    return counts


def harvest_feed(
    feed: FeedRegistry,
    session: httpx2.Client | None = None,
    max_pages: int | None = None,
    now: dt.datetime | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Harvest one feed, using the native ``modified_since`` path when supported.

    ``max_pages`` is a testing cap only: truncating a crawl advances the cursor
    past the pages it didn't fetch, permanently skipping them — don't use it in
    production.

    The record-production is delegated to the feed's :class:`SourceAdapter`
    (OPDS or a non-OPDS source); the staging, dedup and cursor logic below is
    shared by every feed, whatever its format.
    """
    adapter = get_adapter(feed)
    if feed.supports_modified_since:
        return _harvest_native(feed, adapter, session=session, max_pages=max_pages, now=now, dry_run=dry_run)
    return _harvest_by_full_crawl(feed, adapter, session=session, max_pages=max_pages, now=now, dry_run=dry_run)


def _harvest_native(
    feed: FeedRegistry,
    adapter: SourceAdapter,
    session: httpx2.Client | None = None,
    max_pages: int | None = None,
    now: dt.datetime | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Harvest a feed that filters server-side via ``?modified_since=<cursor>``.

    The adapter returns only records modified since the cursor (the server
    filtered them), so every record is kept and its ``modified`` ignored.
    """
    session = _session_for(feed, session)
    now = now or dt.datetime.now(dt.UTC)
    since = _as_utc(feed.last_updated) or EPOCH

    page_state: dict = {}
    staged: dict[str, int] = {}
    records: list[dict[str, Any]] = []
    total = 0
    for record, _modified in adapter.iter_records(feed, since=since, session=session, max_pages=max_pages, state=page_state):
        records.append(record)
        total += 1
        if not dry_run and len(records) >= SUBMIT_BATCH_SIZE:
            _merge_counts(staged, _submit(feed, records))
            logger.info("%s: staged %d records so far", feed.provider_name, total)
            records = []

    if dry_run:
        logger.info("[dry run] %s: %d records, cursor left at %s", feed.provider_name, total, feed.last_updated)
        return {"feed": feed.provider_name, "records": total, "dry_run": True}

    _merge_counts(staged, _submit(feed, records))
    FeedRegistry.advance(feed.id, last_updated=now.replace(tzinfo=None))
    logger.info("harvested %s: %d records (%s)", feed.provider_name, total, _describe(staged))
    return {"feed": feed.provider_name, "records": total, **staged, **page_state}


def _harvest_by_full_crawl(
    feed: FeedRegistry,
    adapter: SourceAdapter,
    session: httpx2.Client | None = None,
    max_pages: int | None = None,
    now: dt.datetime | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """For feeds WITHOUT a ``modified_since`` filter (BWB, and non-OPDS sources).

    Deliberately parallel to :func:`_harvest_native` rather than sharing its body:
    the adapter yields the whole corpus every run and this filters by each
    record's ``modified`` timestamp on our side, parking the cursor at the newest
    one seen. Used for OPDS feeds with no server-side filter (BWB) and for every
    non-OPDS source (Book Dash), which crawl in full by nature.

    A record with ``modified=None`` (a source that can't date its records) is
    always kept and never advances the cursor — change detection is then the only
    gate against re-queueing it.
    """
    session = _session_for(feed, session)
    now = now or dt.datetime.now(dt.UTC)
    since = _as_utc(feed.last_updated) or EPOCH

    page_state: dict = {}
    staged: dict[str, int] = {}
    records: list[dict[str, Any]] = []
    max_modified = since
    total = 0
    # The adapter yields only records it could map (a reject is never yielded),
    # so a record that was never staged can never advance max_modified below.
    for record, modified in adapter.iter_records(feed, since=since, session=session, max_pages=max_pages, state=page_state):
        if modified is not None and modified <= since:
            continue  # already seen; keep scanning (feed order isn't guaranteed)
        if modified is not None:
            max_modified = max(max_modified, modified)
        records.append(record)
        total += 1
        if not dry_run and len(records) >= SUBMIT_BATCH_SIZE:
            _merge_counts(staged, _submit(feed, records))
            logger.info("%s: staged %d records so far", feed.provider_name, total)
            records = []

    if dry_run:
        logger.info("[dry run] %s (full crawl): %d records, cursor left at %s", feed.provider_name, total, feed.last_updated)
        return {"feed": feed.provider_name, "records": total, "dry_run": True}

    _merge_counts(staged, _submit(feed, records))
    # Advance to the newest modified we saw; if nothing was newer, advance to now
    # so an idle feed doesn't re-scan from the same old cursor every run.
    #
    # Clamped to `now`: one publication with a bad `modified` (a provider typo,
    # a bad epoch conversion, clock skew) would otherwise park the cursor in the
    # future. Every subsequent run then filters out every real record, and the
    # `else now` fallback quietly "recovers" the cursor to the present -- so the
    # entire back-catalogue ends up below the cursor and is never harvested
    # again, with no error and a zero exit.
    new_cursor = min(max_modified, now) if max_modified > since else now
    FeedRegistry.advance(feed.id, last_updated=new_cursor.replace(tzinfo=None))
    logger.info("harvested %s (full crawl): %d records (%s)", feed.provider_name, total, _describe(staged))
    return {"feed": feed.provider_name, "records": total, **staged, **page_state}


def harvest_all(session: httpx2.Client | None = None, max_pages: int | None = None, dry_run: bool = False) -> list[dict[str, Any]]:
    """Harvest every ACTIVE registered feed once (the bookworm cron tick).

    Each feed is isolated: one feed erroring (network, parse, submit) is logged
    and reported, but must not starve the feeds that follow it.

    Feeds still `pending` are skipped -- see STATUS_PENDING in registry.py.
    """
    results: list[dict[str, Any]] = []
    for feed in FeedRegistry.all():
        # Only feeds that have been explicitly activated. A newly registered
        # feed is `pending` so it can be inspected and dry-run first; harvesting
        # it by name with --provider still works in the meantime.
        if not feed.is_active:
            logger.info("skipping %s (status=%s; activate it to include it in scheduled runs)", feed.provider_name, feed.status)
            continue
        try:
            results.append(harvest_feed(feed, session=session, max_pages=max_pages, dry_run=dry_run))
        except Exception:
            logger.exception("harvest failed for %s", feed.provider_name)
            results.append({"feed": feed.provider_name, "records": 0, "error": True})
    return results
