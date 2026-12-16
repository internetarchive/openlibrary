"""Service layer for the v1 Imports *Patches* API (``/api/import/patches``).

A **Patch** is one developer contribution: a submit lands in a
:class:`~openlibrary.core.imports.Batch` as an ``import_item`` with status
``needs_review`` and the Courier (``manage-imports``) applies it later. Routing
and the Batch mint go through :mod:`openlibrary.core.imports.projects` (#14961);
async DB on the shared pool, like ``batches``/``projects`` (``docs/core/database.md``).
"""

from __future__ import annotations

import json
import uuid as uuid_lib
from typing import TYPE_CHECKING, Any, Final

from openlibrary.core.async_db import connection, fetch_all, fetch_one, fetch_val
from openlibrary.core.imports.policy import (
    KIND_CREATE,
    KIND_CREATE_TYPED,
    KIND_DELETE,
    KIND_EDIT,
    KIND_MOVE,
    NEEDS_REVIEW,
    detect_patch_kind,
)
from openlibrary.core.imports.projects import ImportProjects
from openlibrary.core.imports.queue import Batch

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from openlibrary.core.imports.projects import ImportProject

#: Back-compat alias kept for callers importing ``REVIEW_STATUS`` from this module.
REVIEW_STATUS = NEEDS_REVIEW

__all__ = [
    "KIND_CREATE",
    "KIND_CREATE_TYPED",
    "KIND_DELETE",
    "KIND_EDIT",
    "KIND_MOVE",
    "REVIEW_STATUS",
    "detect_patch_kind",
]


#: Columns of ``import_item`` the Patch receipt/fetch surfaces.
_PATCH_COLUMNS: Final = (
    "id",
    "batch_id",
    "ia_id",
    "status",
    "ol_key",
    "error",
    "submitter",
)
_PATCH_COLUMN_LIST: Final = ", ".join(_PATCH_COLUMNS)


class PatchError(ValueError):
    """A Patch envelope that cannot be turned into an ``import_item``.

    ``code`` is the shared imports error-vocabulary code; ``uuid`` echoes the
    offending Patch's idempotency key, so a bulk failure can name its line.
    """

    def __init__(self, code: str, detail: str, uuid: str | None = None):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.uuid = uuid


def project_label(submitter: str) -> str:
    """The ``{account}-default`` display label the receipt reports (not routing)."""
    account = submitter.removeprefix("/people/")
    return f"{account}-default"


def _mint_batch(submitter: str):
    """A :data:`~openlibrary.core.imports.projects.MintBatch` that opens a Batch on the routing transaction's connection."""

    async def mint(project: ImportProject, conn: AsyncConnection[Any]) -> int:
        name = f"patches:{submitter.removeprefix('/people/')}:{project.id}:{uuid_lib.uuid4()}"
        cursor = await conn.execute(
            "INSERT INTO import_batch (name, submitter) VALUES (%(name)s, %(submitter)s) RETURNING id",
            {"name": name, "submitter": submitter},
        )
        row = await cursor.fetchone()
        assert row is not None  # INSERT ... RETURNING always yields a row
        return row["id"]

    return mint


async def resolve_batch(submitter: str, *, conn: AsyncConnection[Any] | None = None) -> tuple[Batch, int, str]:
    """Pick the Batch a submit lands in; return ``(batch, project_id, project_label)``.

    Routes into the account's default Project's current open Batch (lazy-creating
    the Project), per :meth:`ImportProjects.resolve_current_batch` (#14961). Pass
    ``conn`` to run on the caller's transaction (so the Batch mint rolls back with
    the submit); without it, routing commits on its own connection. ``project_id``
    scopes idempotency across the Project's rotating Batches (see :func:`create_patch`).
    """
    batch_id, project = await ImportProjects.resolve_current_batch(submitter, _mint_batch(submitter), conn=conn)
    return Batch({"id": batch_id}), project.id, project_label(submitter)


def _normalise_record(record: Any, uuid: str | None) -> str:
    """Serialise a Book Record for storage, raising :class:`PatchError` if it is not an object."""
    if not isinstance(record, dict):
        raise PatchError("type-error", "A Patch's `patch` must be a Book Record object.", uuid=uuid)
    return json.dumps(record, sort_keys=True)


async def create_patch(
    conn: AsyncConnection[Any],
    batch: Batch,
    record: dict,
    submitter: str,
    uuid: str | None = None,
    status: str = REVIEW_STATUS,
    project_id: int | None = None,
) -> dict:
    """Create one Patch in ``batch`` on ``conn`` at ``status`` and return its receipt.

    ``status`` is the per-kind, per-account landing status the policy resolved
    (``needs_review`` for almost everything; ``pending`` for an exempt create).

    Idempotent on a client-supplied ``uuid`` across the Project's Batches (passed
    as ``project_id``), not just the current Batch: Batches rotate (daily by
    default), so a ``(batch_id, uuid)`` dedup alone would let the same ``uuid``
    retried after a new Batch opens duplicate the Patch. The dedup is race-free
    because the submit holds the Project row ``FOR UPDATE`` for its whole
    transaction. Reusing one ``uuid`` across different Projects is a client error
    and is not deduped. Absent a ``uuid`` a random ``ia_id`` is minted (never
    deduped).
    """
    data = _normalise_record(record, uuid)

    if uuid is not None and project_id is not None:
        cursor = await conn.execute(
            "SELECT i.id, i.batch_id, i.status FROM import_item i"
            " JOIN import_batch b ON b.id = i.batch_id"
            " WHERE b.project_id = %(project_id)s AND i.ia_id = %(ia_id)s"
            " ORDER BY i.id LIMIT 1",
            {"project_id": project_id, "ia_id": uuid},
        )
        if existing := await cursor.fetchone():
            return {
                "patch_id": str(existing["id"]),
                "batch_id": existing["batch_id"],
                "status": existing["status"],
                "uuid": uuid,
            }

    ia_id = uuid or f"patch:{uuid_lib.uuid4()}"

    await conn.execute(
        "INSERT INTO import_item (batch_id, ia_id, status, data, submitter)"
        " VALUES (%(batch_id)s, %(ia_id)s, %(status)s, %(data)s, %(submitter)s)"
        " ON CONFLICT (batch_id, ia_id) DO NOTHING",
        {
            "batch_id": batch.id,
            "ia_id": ia_id,
            "status": status,
            "data": data,
            "submitter": submitter,
        },
    )
    cursor = await conn.execute(
        "SELECT id, status FROM import_item WHERE batch_id=%(batch_id)s AND ia_id=%(ia_id)s",
        {"batch_id": batch.id, "ia_id": ia_id},
    )
    row = await cursor.fetchone()
    assert row is not None  # the row exists after the ON CONFLICT insert
    return {
        "patch_id": str(row["id"]),
        "batch_id": batch.id,
        "status": row["status"],
        "uuid": ia_id,
    }


async def submit_patches(submitter: str, patches: list[tuple[dict, str | None, str]]) -> list[dict]:
    """Resolve a Batch and create every Patch of one submit in ONE transaction.

    Each ``patches`` entry is ``(record, uuid, status)`` — the policy-resolved
    landing status per Patch. Batch routing and every ``create_patch`` share one
    connection, so a submit is all-or-nothing: any failure rolls back every
    ``import_item`` *and* the freshly minted Batch -- no orphan Batch, no partial
    Patches.
    """
    receipts: list[dict] = []
    async with connection() as conn:
        batch, project_id, project = await resolve_batch(submitter, conn=conn)
        for record, uuid, status in patches:
            receipt = await create_patch(conn, batch, record, submitter=submitter, uuid=uuid, status=status, project_id=project_id)
            receipt["project"] = project
            receipts.append(receipt)
    return receipts


def _row_to_patch(row: dict[str, Any]) -> dict:
    """Shape an ``import_item`` row as a Patch resource for GET."""
    submitter = row.get("submitter")
    patch: dict[str, Any] = {
        "patch_id": str(row["id"]),
        "batch_id": row["batch_id"],
        "status": row["status"],
        "uuid": row["ia_id"],
        "submitter": submitter,
        "project": project_label(submitter) if submitter else None,
    }
    if row.get("ol_key"):
        patch["ol_key"] = row["ol_key"]
    if row.get("error"):
        patch["error"] = row["error"]
    return patch


async def get_patch(patch_id: int) -> dict | None:
    """Fetch one Patch by its ``patch_id`` (the ``import_item.id``), or ``None``."""
    row = await fetch_one(
        f"SELECT {_PATCH_COLUMN_LIST} FROM import_item WHERE id=%(id)s",
        {"id": patch_id},
    )
    return _row_to_patch(row) if row else None


async def list_patches(
    submitter: str,
    status: str | None = None,
    uuid: str | None = None,
    scope_all: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> tuple[int, list[dict]]:
    """List Patches as ``(total, patches)``.

    Scoped to ``submitter`` unless ``scope_all`` (the privileged wide listing).
    Optionally filtered by ``status`` and/or ``uuid``. Ordered newest first by ``id``.
    """
    conditions = ["1=1"]
    sql_vars: dict[str, Any] = {"limit": limit, "offset": offset}
    if not scope_all:
        conditions.append("submitter=%(submitter)s")
        sql_vars["submitter"] = submitter
    if status:
        conditions.append("status=%(status)s")
        sql_vars["status"] = status
    if uuid:
        conditions.append("ia_id=%(uuid)s")
        sql_vars["uuid"] = uuid
    where = " AND ".join(conditions)

    total = await fetch_val(f"SELECT COUNT(*) FROM import_item WHERE {where}", sql_vars)
    rows = await fetch_all(
        f"SELECT {_PATCH_COLUMN_LIST} FROM import_item WHERE {where} ORDER BY id DESC LIMIT %(limit)s OFFSET %(offset)s",
        sql_vars,
    )
    return total, [_row_to_patch(row) for row in rows]
