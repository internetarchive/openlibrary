"""Feed registry for the BookWorm ingestion service (#12844).

Tracks the provider feeds Open Library ingests (Better World Books, Project
Gutenberg, Lenny, ...) and how far each has been processed — the
``last_updated`` cursor — so the bookworm poller resumes incrementally.

Lives in the Open Library database for v1 (``feed_registry`` table); it moves to
a dedicated bookworm database later. Per-feed connector config lives in the
``data`` blob: ``id_strategy`` (how to derive the publication id) and
``cursor_style`` (how the feed expresses "since"). A row maps to an
:class:`openlibrary.bookworm.opds.Feed`.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import web

from openlibrary.bookworm.opds import Feed
from openlibrary.core import db  # noqa: TID251

logger = logging.getLogger("openlibrary.bookworm.registry")

if TYPE_CHECKING:
    from web.db import ResultSet  # noqa: TID251

CursorStyle = Literal["client", "modified_since"]
"""How a feed lets us fetch only what changed since the last run:

- ``modified_since``: the feed honors a ``?modified_since=<cursor>`` query param
  and filters server-side (Gutenberg, Lenny). This is the desired shape.
- ``client``: the feed has no such param, so it must be crawled in full and
  filtered on our side by each publication's ``modified`` timestamp (currently
  only BWB). Ideally every feed becomes ``modified_since`` and this can be
  dropped along with the full-crawl code path.
"""

CURSOR_CLIENT: CursorStyle = "client"
CURSOR_MODIFIED_SINCE: CursorStyle = "modified_since"

FEED_TYPE_OPDS = "opds"
"""The default ``feed_type``: an OPDS 2.0 feed, parsed by
:class:`openlibrary.bookworm.harvest.OpdsAdapter`.

Any other value names a non-OPDS source adapter (e.g. ``"bookdash"``) that the
harvester dispatches to via ``harvest.get_adapter`` / ``harvest.NON_OPDS_ADAPTERS``.
The column already existed on ``feed_registry``; #14749 made it the dispatch key.
"""

STATUS_PENDING = "pending"
STATUS_ACTIVE = "active"
"""Whether a registered feed is harvested by a scheduled run.

A feed registers as ``pending`` so it can be inspected and dry-run before it is
allowed to write. ``harvest_all`` skips anything that is not active; harvesting
one feed explicitly by ``--provider`` still works, which is what makes the
validate-then-activate rollout possible.

Rows written before this existed carry no status and are treated as active, so
adding this cannot silently stop an already-running feed.
"""


FORCE_FULL_REIMPORT = "force_full_reimport"
"""``data`` key set by the /imports/feeds "Force full re-import" action: the next
successful harvest re-stages every record, skipping the unchanged-acquisitions
gate, then clears it."""


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC).replace(tzinfo=None)


class FeedRegistry(web.storage):
    """A single row of the ``feed_registry`` table."""

    # Columns (annotations so the fields type-check; web.storage holds them):
    id: int
    provider_name: str
    feed_type: str
    url: str
    last_updated: dt.datetime | None
    data: dict
    created: dt.datetime
    updated: dt.datetime

    TABLENAME = "feed_registry"

    @staticmethod
    def _from_row(row: Any) -> FeedRegistry:
        registry = FeedRegistry(row)
        # jsonb comes back as a dict from Postgres but as a string from SQLite.
        raw = registry.get("data")
        if isinstance(raw, str):
            registry.data = json.loads(raw)
        return registry

    @staticmethod
    def find(provider_name: str, url: str) -> FeedRegistry | None:
        rows = db.query(
            "SELECT * FROM feed_registry WHERE provider_name=$provider_name AND url=$url",
            vars={"provider_name": provider_name, "url": url},
        )
        return FeedRegistry._from_row(rows[0]) if rows else None

    @staticmethod
    def get_by_id(id: int) -> FeedRegistry | None:
        rows = db.query("SELECT * FROM feed_registry WHERE id=$id", vars={"id": id})
        return FeedRegistry._from_row(rows[0]) if rows else None

    @staticmethod
    def all() -> list[FeedRegistry]:
        rows: ResultSet = db.query("SELECT * FROM feed_registry ORDER BY id")
        return [FeedRegistry._from_row(row) for row in rows]

    @staticmethod
    def provider_names() -> set[str]:
        """The ``provider_name`` of every registered feed.

        This is the trust anchor for acquisitions: the catalog only writes an
        acquisition whose ``provider_name`` names a registered feed, so records
        arriving through the (privileged) import API cannot mint acquisitions
        for arbitrary providers. See :func:`add_book._save_acquisitions`.
        """
        rows: ResultSet = db.query("SELECT DISTINCT provider_name FROM feed_registry")
        return {row.provider_name for row in rows}

    @staticmethod
    def register(
        provider_name: str,
        url: str,
        feed_type: str = FEED_TYPE_OPDS,
        id_strategy: str = "isbn",
        cursor_style: CursorStyle = CURSOR_CLIENT,
        data: dict | None = None,
    ) -> FeedRegistry | None:
        """Idempotently register a feed (keyed on ``provider_name`` + ``url``).

        ``id_strategy`` and ``cursor_style`` are the connector config; extra
        config may be passed via ``data``. Pass ``cursor_style="modified_since"``
        for feeds that support the server-side filter (Gutenberg, Lenny); the
        conservative default ``client`` (full crawl) works for any feed.
        """
        if existing := FeedRegistry.find(provider_name, url):
            return existing
        blob = {"id_strategy": id_strategy, "cursor_style": cursor_style, "status": "pending", **(data or {})}
        db.insert("feed_registry", provider_name=provider_name, url=url, feed_type=feed_type, data=json.dumps(blob))
        return FeedRegistry.find(provider_name, url)

    @staticmethod
    def set_status(id: int, status: str) -> int:
        """Flip a feed between ``pending`` and ``active``.

        Merges into the existing ``data`` blob: status shares it with the
        connector config, so replacing the blob would drop ``id_strategy`` and
        ``cursor_style``.
        """
        feed = FeedRegistry.get_by_id(id)
        if feed is None:
            raise ValueError(f"no feed with id {id}")
        blob = {**(feed.data or {}), "status": status}
        return db.update("feed_registry", where="id=$id", vars={"id": id}, data=json.dumps(blob), updated=_utcnow())

    @staticmethod
    def advance(id: int, last_updated: dt.datetime, data: dict | None = None, clear_force_full_reimport: bool = False) -> int:
        """Move the processing cursor (``last_updated``) forward.

        ``clear_force_full_reimport`` drops the one-shot flag from the row's
        current ``data``, re-read here so config changed during the run is kept.
        """
        fields: dict[str, Any] = {"last_updated": last_updated, "updated": _utcnow()}
        if data is None and clear_force_full_reimport and (current := FeedRegistry.get_by_id(id)):
            data = {key: value for key, value in (current.data or {}).items() if key != FORCE_FULL_REIMPORT}
        if data is not None:
            fields["data"] = json.dumps(data)
        return db.update("feed_registry", where="id=$id", vars={"id": id}, **fields)

    # --- connector config accessors ---

    @property
    def id_strategy(self) -> str:
        return (self.data or {}).get("id_strategy", "isbn")

    @property
    def local_id_is_ol_edition(self) -> bool:
        """Whether this feed's local id is itself an OL edition number."""
        return bool((self.data or {}).get("local_id_is_ol_edition", False))

    @property
    def cursor_style(self) -> CursorStyle:
        return (self.data or {}).get("cursor_style", CURSOR_CLIENT)

    @property
    def auth_config_key(self) -> str | None:
        """The NAME of the config key holding this feed's credentials, if any.

        This is a *key name*, never a credential: the harvester resolves the
        actual username/password from ``openlibrary.yml`` at fetch time and they
        are never stored on the row. Returning the name lets an admin see that a
        feed is authenticated, and against which config entry, without any secret
        ever leaving the config file. See the no-secret rule in the admin UI.
        """
        return (self.data or {}).get("username_from_config") or None

    @property
    def status(self) -> str:
        return (self.data or {}).get("status", STATUS_ACTIVE)

    @property
    def force_full_reimport(self) -> bool:
        """Whether the next harvest must re-stage every record. See :data:`FORCE_FULL_REIMPORT`."""
        return bool((self.data or {}).get(FORCE_FULL_REIMPORT, False))

    @property
    def is_active(self) -> bool:
        """Whether a scheduled harvest should pick this feed up."""
        return self.status == STATUS_ACTIVE

    @property
    def supports_modified_since(self) -> bool:
        """Whether the feed filters server-side via ``?modified_since=<cursor>``."""
        return self.cursor_style == CURSOR_MODIFIED_SINCE

    def request_url(self, since: dt.datetime) -> str:
        """This feed's fetch URL with the ``modified_since`` cursor injected.

        The cursor is truncated to a date (day granularity), so a run re-requests
        the whole starting day — conservative overlap, never a missed record
        (imports are idempotent).
        """
        parts = urlparse(self.url)
        query = parse_qs(parts.query, keep_blank_values=True)
        query["modified_since"] = [since.date().isoformat()]
        return urlunparse(parts._replace(query=urlencode(query, doseq=True)))

    def to_feed(self) -> Feed:
        """The :class:`~openlibrary.bookworm.opds.Feed` parser config for this row."""
        return Feed(
            provider_name=self.provider_name,
            id_strategy=self.id_strategy,
            local_id_is_ol_edition=self.local_id_is_ol_edition,
        )
