"""Interface to import queue."""

import datetime as dt
import json
import logging
import time
from collections import defaultdict
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, Final

import web
from psycopg2.errors import UndefinedTable  # noqa: TID251
from pydantic import ValidationError

from openlibrary.catalog import add_book
from openlibrary.core import (
    cache,
    db,  # noqa: TID251
)
from openlibrary.utils.request_context import site

logger = logging.getLogger("openlibrary.imports")

STAGED_SOURCES: Final = ("amazon", "idb", "google_books")

IMPORT_ITEM_STATUSES: Final = (
    "staged",
    "needs_review",
    "pending",
    "processing",
    "found",
    "created",
    "modified",
    "failed",
)
"""Every status an ``import_item`` row can have."""

TYPED_CREATE_ROW_STATUS: Final = {
    "created": "created",
    "modified": "modified",
    "matched": "found",
    "referenced": "found",
}
"""Typed-create node outcomes (``typed_creates.ResolvedNode.status``) mapped onto
:data:`IMPORT_ITEM_STATUSES`. A match or a by-key reference links the row to an
existing record -- the ``found`` terminal status -- so no outside-vocabulary value
is ever persisted (which ``Batch.list_summaries`` would reject)."""

BATCH_SORT_COLUMNS: Final = {"added_time": "b.submit_time", "batch_id": "b.id"}
"""Sort keys accepted by :meth:`Batch.list_summaries`, mapped to SQL columns."""

if TYPE_CHECKING:
    from web.db import ResultSet  # noqa: TID251

    from openlibrary.core.models import Edition


def _record_changed(stored: str | None, incoming: str | None) -> bool:
    """Whether a staged record differs from what is already queued.

    Compares parsed JSON rather than raw text so key ordering cannot masquerade
    as a change.

    A NULL ``stored`` means the row already completed and had its data cleared
    by :meth:`ImportItem.set_status`. There is nothing to compare against, so it
    counts as CHANGED: the caller only offers records a feed has already flagged
    as modified, and treating "cannot tell" as "unchanged" would mean a price
    that changes after its first successful import never reaches the catalog
    again -- silently defeating the whole point of the feed. Callers that can
    compare against durable state (the acquisitions table, say) should filter
    before calling.
    """
    if incoming is None:
        return False
    if stored is None:
        return True
    try:
        return json.loads(stored) != json.loads(incoming)
    except TypeError, ValueError:
        # Unparsable stored data: prefer leaving the row alone over re-queuing
        # a corpus on a parse error.
        logger.warning("could not compare staged record; leaving it unchanged")
        return False


def name_to_like_pattern(name: str) -> str:
    """Turn a batch-name search, where ``*`` is a wildcard, into a SQL LIKE pattern (escape ``\\``)."""
    pattern = name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("*", "%")
    return pattern if "*" in name else f"%{pattern}%"


class Batch(web.storage):
    def __init__(self, mapping, *requires, **defaults):
        """
        Initialize some statistics instance attributes yet retain web.storage's __init__ method.
        """
        super().__init__(mapping, *requires, **defaults)
        self.total_submitted: int = 0
        self.total_queued: int = 0
        self.total_skipped: int = 0
        self.items_skipped: set = set()

    @staticmethod
    def find(name: str, create: bool = False) -> Batch:  # type: ignore[return]
        result = db.query("SELECT * FROM import_batch where name=$name", vars=locals())
        if result:
            return Batch(result[0])
        elif create:
            return Batch.new(name)

    @staticmethod
    def new(name: str, submitter: str | None = None) -> Batch:
        db.insert("import_batch", name=name, submitter=submitter)
        return Batch.find(name=name)

    def load_items(self, filename):
        """Adds all the items specified in the filename to this batch."""
        with open(filename) as file:
            items = [line.strip() for line in file if line.strip()]
        self.add_items(items)

    def dedupe_items(self, items: list[dict]) -> list[dict]:
        ia_ids = [item.get("ia_id") for item in items if item.get("ia_id")]
        already_present = {
            row.ia_id
            for row in db.query(
                "SELECT ia_id FROM import_item WHERE ia_id IN $ia_ids",
                vars={"ia_ids": ia_ids},
            )
        }
        # ignore already present
        logger.info(
            "batch %s: %d items are already present, ignoring...",
            self.name,
            len(already_present),
        )

        # Update batch counts
        self.total_submitted = len(ia_ids)
        self.total_skipped = len(already_present)
        self.total_queued = self.total_submitted - self.total_skipped
        self.items_skipped = already_present

        # Those unique items whose ia_id's aren't already present
        return [item for item in items if item.get("ia_id") not in already_present]

    REFRESHABLE_STATUSES = ("created", "modified", "found", "failed")
    """Terminal statuses -- the only rows safe to refresh.

    A row that is ``pending`` or ``staged`` is QUEUED, and ``manage-imports``
    (``import_all`` -> ``find_pending()``) never claims it -- it stays ``pending``
    for the whole in-flight window. So replacing a queued row's ``data`` races a
    worker that has already read the old copy into memory: the worker imports the
    stale record, then ``set_status`` writes the terminal status and NULLs
    ``data``, discarding the update with no error.

    Refusing to touch queued rows removes that race entirely. Nothing is lost:
    once the row reaches a terminal status its ``data`` is NULL, so the next
    harvest that sees a genuine change refreshes it then. ``processing`` is
    excluded too -- it is written only by the on-demand staged path.
    """

    def add_or_refresh_items(self, items: list[dict]) -> dict[str, int]:
        """Insert new items, and refresh CHANGED ones in place instead of skipping.

        ``add_items`` skips anything whose ``ia_id`` already exists, anywhere, at
        any status. That is right for firehose sources -- Amazon price lookups
        and daily archive.org imports re-offer unchanged records constantly, and
        re-queuing them is what previously overwhelmed the database.

        It is wrong for a registered feed, which is a change stream: the provider
        returns a record because it changed, and dropping it discards the update
        we asked for -- a Better World Books price, say. This variant compares
        content and re-queues only what actually differs, so the protection
        against re-processing unchanged records is kept.

        A row whose ``data`` is NULL (cleared by :meth:`ImportItem.set_status`
        once it completed) counts as changed, since there is nothing left to
        compare against and the caller only offers records a feed already
        flagged as modified. Callers with durable prior state should filter
        first -- :mod:`openlibrary.bookworm.harvest` compares against the
        acquisitions table.

        Rows claimed by manage-imports (``status='processing'``) are left alone
        rather than yanked mid-flight.

        Additive and opt-in -- ``add_items`` is untouched, so no existing
        importer changes behaviour.

        :return: counts keyed ``added``, ``refreshed``, ``unchanged``,
            ``skipped_in_flight``.
        """
        normalized = self.normalize_items(items)
        counts = {"added": 0, "refreshed": 0, "unchanged": 0, "skipped_in_flight": 0}
        if not normalized:
            return counts

        ia_ids = [item["ia_id"] for item in normalized if item.get("ia_id")]
        if not ia_ids:
            return counts

        # Scoped to THIS batch. The unique key is (batch_id, ia_id), so the same
        # ia_id can legitimately exist in another importer's batch -- an
        # unscoped read collapses those non-deterministically, and turning that
        # read into a write would let a feed refresh (and effectively steal)
        # another batch's row.
        existing = {
            row.ia_id: row
            for row in db.query(
                "SELECT id, ia_id, data, status FROM import_item WHERE batch_id=$batch_id AND ia_id IN $ia_ids",
                vars={"batch_id": self.id, "ia_ids": ia_ids},
            )
        }

        to_insert = []
        for item in normalized:
            row = existing.get(item.get("ia_id"))
            if row is None:
                to_insert.append(item)
                counts["added"] += 1
                continue
            if row.status not in self.REFRESHABLE_STATUSES:
                # Queued or in flight: leave it for the worker that may already
                # be holding it.
                counts["skipped_in_flight"] += 1
                continue
            if not _record_changed(row.data, item.get("data")):
                counts["unchanged"] += 1
                continue
            # Status predicate closes the window between the SELECT above and
            # this write. ol_key is cleared because the row is no longer a
            # completed import pointing at an edition.
            updated = db.update(
                "import_item",
                where="id=$id AND status=$status",
                vars={"id": row.id, "status": row.status},
                data=item.get("data"),
                status="pending",
                error=None,
                import_time=None,
                ol_key=None,
            )
            if updated:
                counts["refreshed"] += 1
            else:
                counts["skipped_in_flight"] += 1

        if to_insert:
            self._insert_items(to_insert)

        logger.info(
            "batch %s: %d added, %d refreshed, %d unchanged, %d in flight",
            self.name,
            counts["added"],
            counts["refreshed"],
            counts["unchanged"],
            counts["skipped_in_flight"],
        )
        return counts

    def normalize_items(self, items: list[str] | list[dict]) -> list[dict]:
        return [
            (
                {"batch_id": self.id, "ia_id": item}
                if isinstance(item, str)
                else {
                    "batch_id": self.id,
                    # Partner bots set ia_id to eg "partner:978..."
                    "ia_id": item.get("ia_id"),
                    "status": item.get("status", "pending"),
                    "data": (json.dumps(item.get("data"), sort_keys=True) if item.get("data") else None),
                    "submitter": item.get("submitter") or None,
                }
            )
            for item in items
        ]

    @staticmethod
    def _insert_items(items: list[dict]) -> int:
        """Insert normalized rows in one statement, leaving duplicate keys alone, and return how many were inserted."""
        columns = ("batch_id", "ia_id", "status", "data", "submitter")
        values = []
        params = {}
        for index, item in enumerate(items):
            values.append("(" + ", ".join(f"${column}_{index}" for column in columns) + ")")
            # Legacy string items omit status, data, and submitter.
            params.update({f"{column}_{index}": item.get(column, "pending" if column == "status" else None) for column in columns})

        oldb = db.get_db()
        return oldb.query(
            f"""
            INSERT INTO import_item ({", ".join(columns)})
            VALUES {", ".join(values)}
            ON CONFLICT (batch_id, ia_id) DO NOTHING
            """,
            vars=params,
        )

    def add_items(self, items: list[str] | list[dict]) -> int:
        """
        :param items: either a list of `ia_id`  (legacy) or a list of dicts
            containing keys `ia_id` and book `data`. In the case of
            the latter, `ia_id` will be of form e.g. "isbn:1234567890";
            i.e. of a format id_type:value which cannot be a valid IA id.
        :return: how many were added; items already in import_item are skipped
        """
        if not items:
            return 0

        logger.info("batch %s: adding %d items", self.name, len(items))

        items = self.dedupe_items(self.normalize_items(items))
        if not items:
            return 0
        added = self._insert_items(items)
        logger.info("batch %s: added %d items", self.name, added)
        return added

    def retry_failed(self) -> int:
        """Re-queue this batch's failed items, returning how many were re-queued.

        Resubmitting a batch can't do this: ``dedupe_items`` skips every
        ``ia_id`` already in ``import_item``, failed ones included. ``failed``
        is terminal, so no worker is holding these rows, and ``set_status``
        keeps ``data`` on failure, so they can be imported again as-is.
        """
        return db.update(
            "import_item",
            where="batch_id=$batch_id AND status='failed'",
            vars={"batch_id": self.id},
            status="pending",
            error=None,
            import_time=None,
            ol_key=None,
        )

    def pause(self) -> int:
        """Move this batch's pending items to ``needs_review``, returning how many.

        Approving the batch puts them back to ``pending``.
        """
        return db.update(
            "import_item",
            where="batch_id=$batch_id AND status='pending'",
            vars={"batch_id": self.id},
            status="needs_review",
        )

    def get_items(self, status="pending"):
        result = db.where("import_item", batch_id=self.id, status=status)
        return [ImportItem(row) for row in result]

    @staticmethod
    def list_summaries(
        status: str | None = None,
        name: str | None = None,
        sort: str = "added_time",
        order: str = "desc",
        limit: int = 10,
        offset: int = 0,
    ) -> tuple[int, list[web.storage]]:
        """Return ``(total, summaries)`` for one page of batches.

        With ``status``, only batches holding at least one item of that status
        are listed. ``status_counts`` always cover all of a batch's items.

        With ``name``, only batches whose name matches it, ignoring case: ``*``
        matches any run of characters, and a name with no ``*`` matches
        anywhere in the batch name.

        Batches are driven from ``import_batch`` rather than by grouping
        ``import_item``, which has far too many rows to aggregate in full on
        every page view; items are only counted for the batches on the page.
        """
        if status is not None and status not in IMPORT_ITEM_STATUSES:
            raise ValueError(f"invalid import_item status: {status!r}")
        if sort not in BATCH_SORT_COLUMNS or order not in ("asc", "desc"):
            raise ValueError(f"invalid sort: {sort!r} {order!r}")

        conditions = ["1=1"]
        if status:
            conditions.append("b.id IN (SELECT batch_id FROM import_item WHERE status = $status)")
        if name:
            conditions.append("LOWER(b.name) LIKE LOWER($name_pattern) ESCAPE '\\'")
        where = " AND ".join(conditions)
        sql_vars = {"status": status, "name_pattern": name and name_to_like_pattern(name), "limit": limit, "offset": offset}
        total = db.query(f"SELECT COUNT(*) AS count FROM import_batch b WHERE {where}", vars=sql_vars)[0].count
        batches = list(
            db.query(
                f"SELECT b.id AS batch_id, b.name, b.submitter, b.submit_time AS added_time"
                f" FROM import_batch b WHERE {where}"
                f" ORDER BY {BATCH_SORT_COLUMNS[sort]} {order}, b.id {order}"
                " LIMIT $limit OFFSET $offset",
                vars=sql_vars,
            )
        )
        if not batches:
            return total, []

        by_id = {}
        for batch in batches:
            batch.status_counts = {}
            batch.comments = None
            by_id[batch.batch_id] = batch
        counts = db.query(
            "SELECT batch_id, status, COUNT(*) AS count, MIN(comments) AS comments, MAX(submitter) AS submitter"
            " FROM import_item WHERE batch_id IN $batch_ids"
            " GROUP BY batch_id, status ORDER BY batch_id, status",
            vars={"batch_ids": list(by_id)},
        )
        for row in counts:
            batch = by_id[row.batch_id]
            batch.status_counts[row.status] = row.count
            if row.comments is not None and (batch.comments is None or row.comments < batch.comments):
                batch.comments = row.comments
            # import_batch.submitter is not set by every importer.
            batch.submitter = batch.submitter or row.submitter
        return total, batches


class ImportItem(web.storage):
    @staticmethod
    def find_pending(limit=1000):
        if result := db.where("import_item", status="pending", order="id", limit=limit):
            return map(ImportItem, result)

        return None

    def is_pending(self) -> bool:
        """Whether this item is still ``pending`` in the database, e.g. its batch wasn't paused."""
        rows = db.select("import_item", what="status", where="id=$id", vars={"id": self.id})
        return bool(rows) and rows[0].status == "pending"

    @staticmethod
    def find_staged_or_pending(identifiers: Iterable[str], sources: Iterable[str] = STAGED_SOURCES) -> ResultSet:
        """
        Find staged or pending items in import_item matching the ia_id identifiers.

        Given a list of ISBNs as identifiers, creates list of `ia_ids` and
        queries the import_item table for them.

        Generated `ia_ids` have the form `{source}:{identifier}` for each `source`
        in `sources` and `identifier` in `identifiers`.
        """
        ia_ids = [f"{source}:{identifier}" for identifier in identifiers for source in sources]

        query = "SELECT * FROM import_item WHERE status IN ('staged', 'pending') AND ia_id IN $ia_ids"
        return db.query(query, vars={"ia_ids": ia_ids})

    @staticmethod
    def import_first_staged(identifiers: list[str], sources: Iterable[str] = STAGED_SOURCES) -> Edition | None:
        """
        Import the first staged item in import_item matching the ia_id identifiers.

        This changes the status of matching ia_id identifiers to prevent a
        race condition that can result in duplicate imports.
        """
        ia_ids = [f"{source}:{identifier}" for identifier in identifiers for source in sources]

        query_start_processing = "UPDATE import_item SET status = 'processing' WHERE status = 'staged' AND ia_id IN $ia_ids RETURNING *"

        # TODO: Would this be better to update by the specific ID, given
        # we have the IDs? If this approach works generally, it could work for
        # both `staged` and `pending` by making a dictionary of the original
        # `status` values, and restoring all the original values, based on `id`,
        # save for the one upon which import was tested.
        query_finish_processing = "UPDATE import_item SET status = 'staged' WHERE status = 'processing' AND ia_id IN $ia_ids"

        if in_process_items := db.query(query_start_processing, vars={"ia_ids": ia_ids}):
            item: ImportItem = ImportItem(in_process_items[0])
            try:
                return item.single_import()
            except Exception:  # noqa: BLE001
                return None
            finally:
                db.query(query_finish_processing, vars={"ia_ids": ia_ids})

        return None

    def _load_record(self) -> dict | None:
        """Parse this item's queued ``data`` JSON, or None if absent/unparsable."""
        if not self.data:
            return None
        try:
            record = json.loads(self.data)
        except TypeError, ValueError:
            return None
        return record if isinstance(record, dict) else None

    def apply_edit(self, record: dict) -> Edition | None:
        """Apply a queued edit submission; map the outcome to the row status.

        Clean apply -> ``modified``; a verb-precondition conflict -> ``needs_review``
        (keeping its data so it can be rebased, not overwriting newer data); missing
        target or invalid patch -> ``failed``. (IR: edit_submissions, #14750.)
        """
        from openlibrary.core.imports.edit_submissions import (
            EditOutcome,
            apply_edit_submission,
        )

        comment = f"BookWorm edit submission (batch {self.batch_id}, based_on v{record.get('based_on')})"
        try:
            result = apply_edit_submission(record, comment=comment)
        except Exception:
            # A save can raise (permission denied, infogami ClientException,
            # network). Mark the row failed rather than letting it propagate and
            # strand the row at `pending`, re-attempted every drain.
            logger.exception("edit submission apply raised for %s", record.get("key"))
            self.set_status("failed", error="edit-apply-error")
            return None

        if result.outcome == EditOutcome.APPLIED:
            self.set_status("modified", ol_key=result.key)
            return site.get().get(result.key)
        if result.outcome == EditOutcome.CONFLICT:
            # Keep data (do not call set_status, which NULLs it) so the
            # submission can be rebased against the newer version on re-review.
            self._route_to_needs_review(error="version-conflict")
        elif result.outcome == EditOutcome.MISSING:
            self.set_status("failed", error="edit-target-missing")
        else:  # INVALID
            self.set_status("failed", error="edit-invalid")
        return None

    def apply_delete(self, record: dict) -> None:
        """Apply a queued delete Patch; map the outcome to the row status.

        Clean retire -> ``modified`` (a tombstone revision); a missing target or
        invalid body -> ``failed``. (See :mod:`openlibrary.core.imports.deletions`.)
        """
        from openlibrary.core.imports.deletions import apply_delete

        try:
            result = apply_delete(record)
        except Exception:
            logger.exception("delete submission apply raised for %s", record.get("keys"))
            self.set_status("failed", error="delete-apply-error")
            return None

        if result.deleted:
            self.set_status("modified", ol_key=result.keys[0] if result.keys else None)
        else:
            self.set_status("failed", error="delete-target-missing")
        return None

    def apply_create_typed(self, record: dict) -> Edition | None:
        """Apply a queued typed create Patch; map the root node's outcome to the row.

        The whole typed tree is matched-or-created and saved atomically, so a failure
        leaves no partial tree. The row takes the root node's key, and its status
        mapped to the canonical vocabulary via :data:`TYPED_CREATE_ROW_STATUS`.
        (See :mod:`openlibrary.core.imports.typed_creates`.)
        """
        from openlibrary.core.imports.typed_creates import apply_typed_create

        try:
            result = apply_typed_create(record, save=True)
        except Exception:
            logger.exception("typed create submission apply raised")
            self.set_status("failed", error="create-typed-apply-error")
            return None

        if result.success and result.root:
            self.set_status(TYPED_CREATE_ROW_STATUS.get(result.root.status, "found"), ol_key=result.root.key)
            return site.get().get(result.root.key)
        self.set_status("failed", error="create-typed-invalid")
        return None

    def apply_create(self, record: dict | None = None) -> Edition | None:
        """Apply the public Book Record create: parse the raw data and run add_book.load.

        This is the original import path, unchanged; ``record`` is ignored so the
        legacy format handling (MARC/XML as well as JSON) in ``parse_data`` is kept.
        """
        try:
            # Avoids a circular import issue.
            from openlibrary.plugins.importapi.code import parse_data

            edition, _ = parse_data(self.data.encode("utf-8"))
            if edition:
                reply = add_book.load(edition)
                if reply.get("success") and "edition" in reply:
                    edition = reply["edition"]
                    self.set_status(edition["status"], ol_key=edition["key"])  # type: ignore[index]
                    return site.get().get(edition["key"])  # type: ignore[index]
                else:
                    error_code = reply.get("error_code", "unknown-error")
                    self.set_status("failed", error=error_code)
        except ValidationError:
            self.set_status("failed", error="invalid-value")
            return None
        except Exception:  # noqa: BLE001
            self.set_status("failed", error="unknown-error")
            return None
        return None

    def _route_to_needs_review(self, error: str | None = None) -> None:
        """Send a claimed row back to ``needs_review`` without clearing its data."""
        logger.info("route-to-needs-review %s:%s - %s", self.batch_id, self.id, error)
        d = {
            "status": "needs_review",
            "error": error,
            "import_time": dt.datetime.now(dt.UTC).replace(tzinfo=None),
        }
        db.update("import_item", where="id=$id", vars=self, **d)
        self.update(d)

    def _is_project_scoped(self) -> bool:
        """Whether this row's Batch belongs to an Imports Project (a v1 Patches submission).

        A legacy/non-project batch has a NULL ``project_id`` (infobase_schema.sql);
        only a Patches submission routes through a Project. Kind classification (and
        the alpha-gated apply paths it can reach) is confined to these rows, so a
        legacy queue row can never be misread as an edit/typed/delete at apply time.
        """
        rows = db.select("import_batch", what="project_id", where="id=$batch_id", vars={"batch_id": self.batch_id})
        return bool(rows) and rows[0].project_id is not None

    def single_import(self) -> Edition | None:
        """Apply the queued Patch via the policy-chosen path; swallow errors into status.

        The policy module owns the kind vocabulary and names the apply method for each
        kind (see #13775 / #14750), so the Courier dispatches by data rather than a
        per-kind ``if`` ladder. A non-JSON body (MARC/XML), and every legacy
        (non-Project) row, is a public Book Record create. Delete returns no Edition;
        every other kind returns the saved record.
        """
        from openlibrary.core.imports.policy import KIND_CREATE, detect_patch_kind, policy_for

        record = self._load_record()
        kind = detect_patch_kind(record) if record is not None and self._is_project_scoped() else KIND_CREATE
        policy = policy_for(kind) if kind is not None else None
        if policy is None or not policy.implemented:
            self.set_status("failed", error="unsupported-kind")
            return None
        return getattr(self, policy.apply)(record)

    @staticmethod
    def find_by_identifier(identifier):
        result = db.where("import_item", ia_id=identifier)
        if result:
            return ImportItem(result[0])

    @staticmethod
    def bulk_mark_pending(identifiers: list[str], sources: Iterable[str] = STAGED_SOURCES):
        """
        Given a list of ISBNs, creates list of `ia_ids` and queries the import_item
        table the `ia_ids`.

        Generated `ia_ids` have the form `{source}:{id}` for each `source` in `sources`
        and `id` in `identifiers`.
        """
        ia_ids = []
        for id in identifiers:
            ia_ids += [f"{source}:{id}" for source in sources]

        query = "UPDATE import_item SET status = 'pending' WHERE status = 'staged' AND ia_id IN $ia_ids"
        db.query(query, vars={"ia_ids": ia_ids})

    def set_status(self, status, error=None, ol_key=None):
        id_ = self.ia_id or f"{self.batch_id}:{self.id}"
        logger.info("set-status %s - %s %s %s", id_, status, error, ol_key)
        d = {
            "status": status,
            "error": error,
            "ol_key": ol_key,
            "import_time": dt.datetime.now(dt.UTC).replace(tzinfo=None),
        }
        if status != "failed":
            d = dict(**d, data=None)
        db.update("import_item", where="id=$id", vars=self, **d)
        self.update(d)

    def mark_failed(self, error):
        self.set_status(status="failed", error=error)

    def mark_found(self, ol_key):
        self.set_status(status="found", ol_key=ol_key)

    def mark_created(self, ol_key):
        self.set_status(status="created", ol_key=ol_key)

    def mark_modified(self, ol_key):
        self.set_status(status="modified", ol_key=ol_key)

    @classmethod
    def delete_items(cls, ia_ids: list[str], batch_id: int | None = None, _test: bool = False):
        oldb = db.get_db()
        data: dict[str, Any] = {
            "ia_ids": ia_ids,
        }

        where = "ia_id IN $ia_ids"

        if batch_id:
            data["batch_id"] = batch_id
            where += " AND batch_id=$batch_id"

        return oldb.delete("import_item", where=where, vars=data, _test=_test)


class Stats:
    """Import Stats."""

    @staticmethod
    def get_imports_per_hour():
        """Returns the number imports happened in past one hour duration."""
        try:
            result = db.query("SELECT count(*) as count FROM import_item WHERE import_time > CURRENT_TIMESTAMP - interval '1' hour")
        except UndefinedTable:
            logger.exception("Database table import_item may not exist on localhost")
            return 0
        return result[0].count

    @staticmethod
    def _get_count(status=None):
        where = "status=$status" if status else "1=1"
        try:
            rows = db.select("import_item", what="count(*) as count", where=where, vars=locals())
        except UndefinedTable:
            logger.exception("Database table import_item may not exist on localhost")
            return 0
        return rows[0].count

    @classmethod
    def get_count(cls, status=None, use_cache=False):
        return (
            cache.background_memoize(
                cls._get_count,
                "imports.get_count",
                timeout=5 * 60,
            )
            if use_cache
            else cls._get_count
        )(status=status)

    @staticmethod
    def get_count_by_status(date=None):
        rows = db.query("SELECT status, count(*) FROM import_item GROUP BY status")
        return {row.status: row.count for row in rows}

    @staticmethod
    def _get_count_by_date_status(ndays=10):
        try:
            result = db.query(
                "SELECT added_time::date as date, status, count(*)"
                " FROM import_item "
                " WHERE added_time > current_date - interval '$ndays' day"
                " GROUP BY 1, 2"
                " ORDER BY 1 desc",
                vars=locals(),
            )
        except UndefinedTable:
            logger.exception("Database table import_item may not exist on localhost")
            return []
        d = defaultdict(dict)
        for row in result:
            d[row.date][row.status] = row.count
        date_counts = sorted(d.items(), reverse=True)
        return date_counts

    @classmethod
    def get_count_by_date_status(cls, ndays=10, use_cache=False):
        if use_cache:
            date_counts = cache.background_memoize(
                cls._get_count_by_date_status,
                "imports.get_count_by_date_status",
                timeout=60 * 60,
            )(ndays=ndays)
            # Don't cache today
            date_counts[0] = cache.background_memoize(
                cls._get_count_by_date_status,
                "imports.get_count_by_date_status_today",
                timeout=60 * 3,
            )(ndays=1)[0]
            return date_counts
        return cls._get_count_by_date_status(ndays=ndays)

    @staticmethod
    def _get_books_imported_per_day():
        def date2millis(date):
            return time.mktime(date.timetuple()) * 1000

        try:
            query = """
            SELECT import_time::date as date, count(*) as count
            FROM import_item WHERE status ='created'
            GROUP BY 1 ORDER BY 1
            """
            rows = db.query(query)
        except UndefinedTable:
            logger.exception("Database table import_item may not exist on localhost")
            return []
        return [[date2millis(row.date), row.count] for row in rows]

    @classmethod
    def get_books_imported_per_day(cls, use_cache=False):
        return (
            cache.background_memoize(
                cls._get_books_imported_per_day,
                "import_stats.get_books_imported_per_day",
                timeout=60 * 60,
            )
            if use_cache
            else cls._get_books_imported_per_day
        )()

    # web.db's `order=` kwarg is not parameterized; restrict to a fixed set
    # so this stays robust even if a future caller forwards user input as the
    # `order` argument (the bug shape fixed for /merges in PR #12460).
    _ALLOWED_ORDERS: Final = {
        None: None,
        "import_time desc": "import_time desc",
        "import_time asc": "import_time asc",
        "added_time desc": "added_time desc",
        "added_time asc": "added_time asc",
    }

    @staticmethod
    def get_items(date=None, order=None, limit=None):
        """Returns all rows with given added date."""
        if order not in Stats._ALLOWED_ORDERS:
            raise ValueError(f"Invalid order: {order!r}. Must be one of {list(Stats._ALLOWED_ORDERS)}.")
        order = Stats._ALLOWED_ORDERS[order]
        where = "added_time::date = $date" if date else "1 = 1"
        try:
            return db.select("import_item", where=where, order=order, limit=limit, vars=locals())
        except UndefinedTable:
            logger.exception("Database table import_item may not exist on localhost")
            return []

    @staticmethod
    def get_items_summary(date):
        """Returns all rows with given added date."""
        rows = db.query(
            "SELECT status, count(*) as count FROM import_item WHERE added_time::date = $date GROUP BY status",
            vars=locals(),
        )
        return {"counts": {row.status: row.count for row in rows}}
