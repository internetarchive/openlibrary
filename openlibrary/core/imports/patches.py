"""Service layer for the v1 Imports *Patches* API (``/api/import/patches``).

A **Patch** is the unit of contribution a developer submits. This module wraps
today's working *create* path (a Book Record applied by :func:`add_book.load`)
in the settled v1 REST shape: a submit lands in a :class:`~openlibrary.core.imports.Batch`
as an ``import_item`` with status ``needs_review`` (review-by-default), and the
Courier (``manage-imports``) applies it on a later pass. This is distinct from
the legacy privileged ``POST /api/import``, which writes straight to the Catalog
and is left untouched.

Batch routing is behind the :func:`resolve_batch` seam: an unbatched submit joins
the account's default Project's current open Batch (per ``batch_cycle``) rather
than minting a fresh Batch each time. Routing lives in
:mod:`openlibrary.core.imports.projects` (#14961).
"""

from __future__ import annotations

import json
import uuid as uuid_lib
from typing import TYPE_CHECKING, Any, Final

from openlibrary.core import db  # noqa: TID251
from openlibrary.core.imports.projects import ImportProjects
from openlibrary.core.imports.queue import Batch

if TYPE_CHECKING:
    import web
    from psycopg import AsyncConnection

    from openlibrary.core.imports.projects import ImportProject

#: The status a submitted Patch lands in: held for a human to approve before the
#: Courier applies it. Review-by-default is the whole point of the patches path.
REVIEW_STATUS: Final = "needs_review"

#: The Patch operations the ``/api/import/patches`` endpoint dispatches on. Only
#: ``create`` is implemented in P1; ``edit`` (#14750) and ``move`` (#13775, P4)
#: are reserved so the endpoint is one dispatch point, not three endpoints.
KIND_CREATE: Final = "create"
KIND_EDIT: Final = "edit"
KIND_MOVE: Final = "move"

#: Keys that mark an *edit* Patch's value-based change (the settled #14750 IR).
_EDIT_KEYS: Final = frozenset({"based_on", "set", "add", "remove", "unset"})


def detect_patch_kind(record: dict) -> str:
    """Classify a Patch's `patch` body as ``create``, ``edit`` or ``move``.

    An explicit ``op`` wins (forward-compatible with a typed envelope); otherwise
    the shape decides, matching the edit workstream's convention — an edit carries
    a ``based_on`` precondition and/or value-based ``set``/``add``/``remove``/
    ``unset`` ops. Anything else is a create (a Book Record body). ``move`` has no
    settled shape yet, so it is only reached via an explicit ``op: "move"``.
    """
    op = record.get("op")
    if op in (KIND_CREATE, KIND_EDIT, KIND_MOVE):
        return op
    if _EDIT_KEYS & record.keys():
        return KIND_EDIT
    return KIND_CREATE


#: Columns of ``import_item`` the Patch receipt/fetch surfaces.
_PATCH_COLUMNS: Final = (
    "id",
    "batch_id",
    "ia_id",
    "status",
    "data",
    "ol_key",
    "error",
    "submitter",
    "added_time",
    "import_time",
)


class PatchError(ValueError):
    """A Patch envelope that cannot be turned into an ``import_item``.

    ``code`` is the shared imports error vocabulary code (surfaced by the API as
    the ``problem+json`` ``type``); ``uuid`` echoes the offending Patch's
    idempotency key when there is one, so a bulk failure can name its line.
    """

    def __init__(self, code: str, detail: str, uuid: str | None = None):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.uuid = uuid


def project_label(submitter: str) -> str:
    """The Project name the receipt reports — a display label, not routing.

    v1 derives ``{account}-default`` so the receipt matches the settled shape
    without a new table. ``import_projects`` turns this into a real, routable
    Project; nothing here routes on it.
    """
    account = submitter.removeprefix("/people/")
    return f"{account}-default"


def resolve_batch(submitter: str) -> tuple[Batch, str]:
    """Pick the Batch a submit lands in; return ``(batch, project_label)``.

    Routes an unbatched submit into the account's default Project's current open
    Batch (lazy-creating the Project on first submit) via
    :meth:`ImportProjects.resolve_current_batch`; same-cycle submits join the same
    Batch (#14961).

    Transaction boundary: routing commits the Batch mint on the async pool's
    ``FOR UPDATE`` transaction *before* returning, so it is NOT rolled back by the
    caller's sync :func:`submit_patches` transaction -- a submit that fails after
    routing leaves an empty, self-healing orphan Batch on the mint path. The Patch
    rows stay all-or-nothing (see :func:`submit_patches`).
    """

    async def mint_batch(project: ImportProject, conn: AsyncConnection[Any]) -> int:
        """Open a new Batch on the routing transaction's connection; return its id.

        Runs inside :meth:`ImportProjects.resolve_current_batch`'s ``FOR UPDATE``
        transaction (committed before the sync submit transaction), keeping the
        sync :class:`Batch` model off the async path.
        """
        name = f"patches:{submitter.removeprefix('/people/')}:{project.id}:{uuid_lib.uuid4()}"
        cursor = await conn.execute(
            "INSERT INTO import_batch (name, submitter) VALUES (%(name)s, %(submitter)s) RETURNING id",
            {"name": name, "submitter": submitter},
        )
        row = await cursor.fetchone()
        assert row is not None  # INSERT ... RETURNING always yields a row
        return row["id"]

    batch_id, _project = ImportProjects.resolve_current_batch_sync(submitter, mint_batch)
    # create_patch only reads batch.id; the row is already committed.
    return Batch({"id": batch_id}), project_label(submitter)


def _normalise_record(record: Any, uuid: str | None) -> str:
    """Serialise a Book Record for storage, raising :class:`PatchError` if it is not an object."""
    if not isinstance(record, dict):
        raise PatchError("type-error", "A Patch's `patch` must be a Book Record object.", uuid=uuid)
    return json.dumps(record, sort_keys=True)


def create_patch(
    batch: Batch,
    record: dict,
    submitter: str,
    uuid: str | None = None,
) -> dict:
    """Create one ``needs_review`` Patch in ``batch`` and return its receipt.

    Idempotent on ``(batch_id, uuid)``: the same ``uuid`` twice in one submit
    yields one Patch, not a duplicate. ``uuid`` becomes the row's ``ia_id`` (the
    import queue's per-batch dedup key); absent, a random one is minted.
    """
    ia_id = uuid or f"patch:{uuid_lib.uuid4()}"
    data = _normalise_record(record, uuid)

    oldb = db.get_db()
    oldb.query(
        "INSERT INTO import_item (batch_id, ia_id, status, data, submitter)"
        " VALUES ($batch_id, $ia_id, $status, $data, $submitter)"
        " ON CONFLICT (batch_id, ia_id) DO NOTHING",
        vars={
            "batch_id": batch.id,
            "ia_id": ia_id,
            "status": REVIEW_STATUS,
            "data": data,
            "submitter": submitter,
        },
    )
    rows = db.query(
        "SELECT id, status FROM import_item WHERE batch_id=$batch_id AND ia_id=$ia_id",
        vars={"batch_id": batch.id, "ia_id": ia_id},
    )
    row = rows[0]
    return {
        "patch_id": str(row.id),
        "batch_id": batch.id,
        "status": row.status,
        "uuid": ia_id,
    }


def submit_patches(submitter: str, pairs: list[tuple[dict, str | None]]) -> list[dict]:
    """Resolve a Batch and create every Patch of one submit in a SINGLE transaction.

    Patch atomicity (the v1 contract): every ``create_patch`` runs inside one sync
    ``oldb.transaction()``, so if any Patch fails, *all* the submit's ``import_item``
    rows roll back -- a partial submit never leaves orphan Patches.

    The minted Batch is NOT covered by that rollback: ``resolve_batch`` commits it on
    the async pool before this transaction (see :func:`resolve_batch`). So a submit
    that fails on the mint path leaves one empty, self-healing Batch (no items ->
    Courier applies nothing, not counted by the review queue #14993, reused next
    same-cycle submit). Unifying ``create_patch`` onto the async pool for full
    rollback is a tracked fast-follow.
    """
    oldb = db.get_db()
    receipts: list[dict] = []
    with oldb.transaction():
        batch, project = resolve_batch(submitter)
        for record, uuid in pairs:
            receipt = create_patch(batch, record, submitter=submitter, uuid=uuid)
            receipt["project"] = project
            receipts.append(receipt)
    return receipts


def _row_to_patch(row: web.storage) -> dict:
    """Shape an ``import_item`` row as a Patch resource for GET."""
    submitter = row.get("submitter")
    patch: dict[str, Any] = {
        "patch_id": str(row.id),
        "batch_id": row.batch_id,
        "status": row.status,
        "uuid": row.ia_id,
        "submitter": submitter,
        "project": project_label(submitter) if submitter else None,
    }
    if row.get("ol_key"):
        patch["ol_key"] = row.ol_key
    if row.get("error"):
        patch["error"] = row.error
    return patch


def get_patch(patch_id: int) -> dict | None:
    """Fetch one Patch by its ``patch_id`` (the ``import_item.id``), or ``None``."""
    rows = db.query(
        f"SELECT {', '.join(_PATCH_COLUMNS)} FROM import_item WHERE id=$id",
        vars={"id": patch_id},
    )
    return _row_to_patch(rows[0]) if rows else None


def list_patches(
    submitter: str,
    status: str | None = None,
    uuid: str | None = None,
    scope_all: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> tuple[int, list[dict]]:
    """List Patches as ``(total, patches)``.

    Scoped to ``submitter`` unless ``scope_all`` (the privileged wide listing,
    gated at the endpoint). Optionally filtered by ``status`` and/or ``uuid``
    (the submitter's idempotency key). Ordered newest first by ``id``.
    """
    conditions = ["1=1"]
    sql_vars: dict[str, Any] = {"limit": limit, "offset": offset}
    if not scope_all:
        conditions.append("submitter=$submitter")
        sql_vars["submitter"] = submitter
    if status:
        conditions.append("status=$status")
        sql_vars["status"] = status
    if uuid:
        conditions.append("ia_id=$uuid")
        sql_vars["uuid"] = uuid
    where = " AND ".join(conditions)

    total = db.query(f"SELECT COUNT(*) AS count FROM import_item WHERE {where}", vars=sql_vars)[0].count
    rows = db.query(
        f"SELECT {', '.join(_PATCH_COLUMNS)} FROM import_item WHERE {where} ORDER BY id DESC LIMIT $limit OFFSET $offset",
        vars=sql_vars,
    )
    return total, [_row_to_patch(row) for row in rows]
