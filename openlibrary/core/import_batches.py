"""Service layer for the v1 Imports *Batches* API (``/api/import/batches``).

A **Batch** is an explicit, named group of Patches -- the next level up from a
single Patch (``import_item``) and below a Project. Creating one gives a
developer a stable ``batch_id`` to submit Patches against and to poll for
status, instead of letting every submit mint its own one-off Batch. Each Batch
belongs to a **Project** (:mod:`openlibrary.core.import_projects`): the one named
in the create request, or the account's **default** Project when none is given.

Shape: **project -> batches -> patches**. This module owns the *batch* layer:
creating a Batch row (stamped with its Project), fetching one with its item
status counts, and listing an account's Batches. A Patch is an ``import_item``
(``batch_id`` -> ``import_batch``); the Patches layer is
:mod:`openlibrary.core.import_patches`.

New-code DB rules (``docs/core/database.md``): this is async psycopg3 on the
shared pool (:mod:`openlibrary.core.async_db`), the same path as the
``import_projects`` model it integrates with -- so the Batch<->Project join and
the per-Batch item counts are plain SQL on one connection, with no sync/async
bridge. The legacy sync :class:`~openlibrary.core.imports.Batch` model (web.py
``db``) is untouched; this creates ``import_batch`` rows directly.

Contract: the Imports developer portal (``/developers/imports``) and epic #13775.
"""

from __future__ import annotations

import uuid as uuid_lib
from typing import Any, Final

from openlibrary.core.async_db import fetch_all, fetch_one
from openlibrary.core.import_projects import ImportProject, ImportProjects

#: ``import_item`` statuses that mean a Patch is still in flight (queued or being
#: worked), as opposed to a terminal outcome. Drives the Batch status rollup.
_IN_FLIGHT_STATUSES: Final = ("needs_review", "pending", "processing", "staged")

#: The Batch status rollup values :func:`derive_status` reports.
STATUS_EMPTY: Final = "empty"
STATUS_NEEDS_REVIEW: Final = "needs_review"
STATUS_PROCESSING: Final = "processing"
STATUS_COMPLETE: Final = "complete"


class BatchError(ValueError):
    """A Batch request that cannot be satisfied (e.g. an unknown Project).

    ``code`` is the shared imports error vocabulary code (surfaced by the API as
    the ``problem+json`` ``type``); the endpoint maps it to the matching HTTP
    status. Keeps this service free of HTTP concerns, like
    :class:`~openlibrary.core.import_patches.PatchError`.
    """

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code
        self.detail = detail


def derive_status(counts: dict[str, int]) -> str:
    """Roll a Batch's per-status item ``counts`` up to one headline status.

    Precedence (most-actionable first): a Batch with any ``needs_review`` item is
    ``needs_review``; else one with any in-flight (``pending``/``processing``/
    ``staged``) item is ``processing``; else -- every item terminal -- it is
    ``complete``. A Batch with no items is ``empty``. ``counts`` stays the source
    of truth; this is a convenience label.
    """
    if not counts:
        return STATUS_EMPTY
    if counts.get(STATUS_NEEDS_REVIEW):
        return STATUS_NEEDS_REVIEW
    if any(counts.get(status) for status in ("pending", "processing", "staged")):
        return STATUS_PROCESSING
    return STATUS_COMPLETE


def _batch_dict(row: dict[str, Any], counts: dict[str, int]) -> dict[str, Any]:
    """Shape an ``import_batch`` row (joined to its Project) as a Batch resource."""
    added_time = row.get("submit_time")
    return {
        "batch_id": row["id"],
        "name": row.get("name"),
        "project": row.get("project"),
        "submitter": row.get("submitter"),
        "status": derive_status(counts),
        "counts": counts,
        "added_time": added_time.isoformat() if added_time is not None else None,
    }


async def resolve_project(owner: str, project_name: str | None = None) -> ImportProject:
    """Resolve the Project a new Batch belongs to.

    No ``project_name`` (or the literal default name) resolves to ``owner``'s
    default Project, created on first use. Any other name must already exist for
    ``owner`` -- Projects are created through the Projects API, not implicitly
    here -- or this raises :class:`BatchError` (``not-found``).
    """
    if project_name in (None, "", ImportProjects.DEFAULT_NAME):
        return await ImportProjects.get_or_create_default(owner)
    project = await ImportProjects.get_by_owner_and_name(owner, project_name)
    if project is None:
        raise BatchError("not-found", f"No Project named {project_name!r} for this account.")
    return project


async def _status_counts(batch_id: int) -> dict[str, int]:
    """The ``{status: count}`` of one Batch's items (empty if it has none)."""
    rows = await fetch_all(
        "SELECT status, COUNT(*) AS count FROM import_item WHERE batch_id = %(batch_id)s GROUP BY status",
        {"batch_id": batch_id},
    )
    return {row["status"]: row["count"] for row in rows}


async def create_batch(owner: str, name: str | None = None, project_name: str | None = None) -> dict[str, Any]:
    """Create one Batch for ``owner`` and return its receipt.

    The Batch is stamped with its Project (the named one, or ``owner``'s default)
    so it shows up under ``GET /api/import/projects/{id}``. ``name`` is a free
    label -- not unique -- defaulting to a generated one; the ``batch_id`` is the
    identifier. A fresh Batch always starts ``empty``.
    """
    project = await resolve_project(owner, project_name)
    batch_name = name or f"batch:{owner}:{uuid_lib.uuid4()}"
    row = await fetch_one(
        "INSERT INTO import_batch (name, submitter, project_id) VALUES (%(name)s, %(submitter)s, %(project_id)s) RETURNING id, name, submitter, submit_time",
        {"name": batch_name, "submitter": owner, "project_id": project.id},
    )
    assert row is not None  # INSERT ... RETURNING always yields a row
    row["project"] = project.name
    return _batch_dict(row, {})


async def get_batch(batch_id: int) -> dict[str, Any] | None:
    """Fetch one Batch -- its Project, submitter and per-status item counts -- or ``None``."""
    row = await fetch_one(
        "SELECT b.id, b.name, b.submitter, b.submit_time, p.name AS project"
        " FROM import_batch b LEFT JOIN import_projects p ON b.project_id = p.id"
        " WHERE b.id = %(batch_id)s",
        {"batch_id": batch_id},
    )
    if row is None:
        return None
    counts = await _status_counts(batch_id)
    return _batch_dict(row, counts)


async def list_batches(
    owner: str,
    status: str | None = None,
    project_name: str | None = None,
    scope_all: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> tuple[int, list[dict[str, Any]]]:
    """List Batches as ``(total, batches)``, newest first.

    Scoped to ``owner`` unless ``scope_all`` (the privileged wide listing, gated
    at the endpoint). ``status`` keeps only Batches holding at least one item of
    that status; ``project_name`` keeps only Batches in a Project of that name
    (the caller's, or anyone's under ``scope_all``). Each Batch carries its full
    per-status ``counts`` regardless of the ``status`` filter.
    """
    conditions = ["1=1"]
    sql_vars: dict[str, Any] = {"limit": limit, "offset": offset}
    if not scope_all:
        conditions.append("b.submitter = %(owner)s")
        sql_vars["owner"] = owner
    if status:
        conditions.append("b.id IN (SELECT batch_id FROM import_item WHERE status = %(status)s)")
        sql_vars["status"] = status
    if project_name:
        # Resolve the Project name to id(s): one for the caller (names are unique
        # per owner), possibly several across owners under scope_all. A name that
        # matches no Project yields no Batches, not an error.
        if scope_all:
            conditions.append("b.project_id IN (SELECT id FROM import_projects WHERE name = %(project_name)s)")
        else:
            conditions.append("b.project_id IN (SELECT id FROM import_projects WHERE name = %(project_name)s AND owner = %(owner)s)")
        sql_vars["project_name"] = project_name
    where = " AND ".join(conditions)

    total = (await fetch_one(f"SELECT COUNT(*) AS count FROM import_batch b WHERE {where}", sql_vars))["count"]  # type: ignore[index]
    rows = await fetch_all(
        f"SELECT b.id, b.name, b.submitter, b.submit_time, p.name AS project"
        f" FROM import_batch b LEFT JOIN import_projects p ON b.project_id = p.id"
        f" WHERE {where} ORDER BY b.id DESC LIMIT %(limit)s OFFSET %(offset)s",
        sql_vars,
    )
    if not rows:
        return total, []

    counts_by_id = await _counts_for_batches([row["id"] for row in rows])
    return total, [_batch_dict(row, counts_by_id.get(row["id"], {})) for row in rows]


async def _counts_for_batches(batch_ids: list[int]) -> dict[int, dict[str, int]]:
    """Per-status item counts for several Batches at once, keyed by ``batch_id``."""
    rows = await fetch_all(
        "SELECT batch_id, status, COUNT(*) AS count FROM import_item WHERE batch_id = ANY(%(batch_ids)s) GROUP BY batch_id, status",
        {"batch_ids": batch_ids},
    )
    counts_by_id: dict[int, dict[str, int]] = {}
    for row in rows:
        counts_by_id.setdefault(row["batch_id"], {})[row["status"]] = row["count"]
    return counts_by_id
