"""Service layer for the v1 Imports Batches API (``/api/import/batches``).

A Batch is a named group of Patches (``import_item``) belonging to a Project;
this owns creating, fetching (with per-status item counts) and listing Batch
rows. Async psycopg3 on the shared pool, matching the ``import_projects`` model
it joins; the legacy sync :class:`~openlibrary.core.imports.Batch` is untouched.
"""

from __future__ import annotations

import uuid as uuid_lib
from typing import Any, Final

from openlibrary.core import cache
from openlibrary.core.async_db import fetch_all, fetch_one, fetch_val
from openlibrary.core.imports.projects import ImportProject, ImportProjects
from openlibrary.utils import dateutil
from openlibrary.utils.async_utils import async_bridge

#: In-flight ``import_item`` statuses. ``needs_review`` is excluded deliberately:
#: it rolls up ahead of these (see :func:`derive_status`).
_IN_FLIGHT_STATUSES: Final = ("pending", "processing", "staged")

#: Batch status rollup values. Three reuse ``import_item`` status names
#: (``imports.IMPORT_ITEM_STATUSES``); ``empty`` and ``complete`` are derived.
#: ``counts`` stays authoritative -- the UI renders the full distribution, not
#: a single rollup.
STATUS_EMPTY: Final = "empty"
STATUS_NEEDS_REVIEW: Final = "needs_review"
STATUS_PROCESSING: Final = "processing"
STATUS_FAILED: Final = "failed"
STATUS_COMPLETE: Final = "complete"


class BatchError(ValueError):
    """A Batch request that cannot be satisfied (e.g. an unknown Project).

    ``code`` maps to the problem+json ``type`` and HTTP status at the endpoint,
    like :class:`~openlibrary.core.imports.patches.PatchError`.
    """

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code
        self.detail = detail


def derive_status(counts: dict[str, int]) -> str:
    """Roll per-status item ``counts`` up to one headline status.

    Precedence (``counts`` stays the source of truth): ``empty`` (no items) ->
    ``needs_review`` -> ``processing`` (any in-flight) -> ``failed`` ->
    ``complete`` (all terminal success).
    """
    if not counts:
        return STATUS_EMPTY
    if counts.get(STATUS_NEEDS_REVIEW):
        return STATUS_NEEDS_REVIEW
    if any(counts.get(status) for status in _IN_FLIGHT_STATUSES):
        return STATUS_PROCESSING
    if counts.get(STATUS_FAILED):
        return STATUS_FAILED
    return STATUS_COMPLETE


def _batch_dict(row: dict[str, Any], counts: dict[str, int]) -> dict[str, Any]:
    """Shape an ``import_batch`` row (joined to its Project) as a Batch resource."""
    added_time = row.get("submit_time")
    return {
        "batch_id": row["id"],
        "name": row.get("name"),
        # project_id is the stable key (project names are mutable); project is a label.
        "project_id": row.get("project_id"),
        "project": row.get("project"),
        "submitter": row.get("submitter"),
        "status": derive_status(counts),
        "counts": counts,
        "added_time": added_time.isoformat() if added_time is not None else None,
    }


async def resolve_project(owner: str, project_id: int | None = None) -> ImportProject:
    """Resolve the Project a new Batch belongs to, by numeric id.

    No ``project_id`` -> ``owner``'s default Project (created on first use). A
    given id must exist and belong to ``owner``, else raises :class:`BatchError`
    as ``not-found`` (hiding others' Projects rather than 403).
    """
    if project_id is None:
        return await ImportProjects.get_or_create_default(owner)
    project = await ImportProjects.get(project_id)
    if project is None or project.owner != owner:
        raise BatchError("not-found", f"No Project {project_id} for this account.")
    return project


async def _status_counts(batch_id: int) -> dict[str, int]:
    """The ``{status: count}`` of one Batch's items (empty if it has none)."""
    rows = await fetch_all(
        "SELECT status, COUNT(*) AS count FROM import_item WHERE batch_id = %(batch_id)s GROUP BY status",
        {"batch_id": batch_id},
    )
    return {row["status"]: row["count"] for row in rows}


async def create_batch(owner: str, name: str | None = None, project_id: int | None = None) -> dict[str, Any]:
    """Create one Batch for ``owner`` and return its receipt.

    Stamped with its Project (``project_id`` or ``owner``'s default). ``name`` is
    a free, non-unique label, generated if omitted; a fresh Batch starts ``empty``.
    """
    project = await resolve_project(owner, project_id)
    batch_name = name or f"batch:{owner}:{uuid_lib.uuid4()}"
    row = await fetch_one(
        "INSERT INTO import_batch (name, submitter, project_id) VALUES (%(name)s, %(submitter)s, %(project_id)s) RETURNING id, name, submitter, submit_time",
        {"name": batch_name, "submitter": owner, "project_id": project.id},
    )
    assert row is not None  # INSERT ... RETURNING always yields a row
    row["project_id"] = project.id
    row["project"] = project.name
    return _batch_dict(row, {})


async def get_batch(batch_id: int) -> dict[str, Any] | None:
    """Fetch one Batch -- its Project, submitter and per-status item counts -- or ``None``."""
    row = await fetch_one(
        "SELECT b.id, b.name, b.submitter, b.submit_time, b.project_id, p.name AS project"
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
    project_id: int | None = None,
    scope_all: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> tuple[int, list[dict[str, Any]]]:
    """List Batches as ``(total, batches)``, newest first.

    Scoped to ``owner`` unless ``scope_all``. ``status`` keeps Batches holding an
    item of that status; ``project_id`` keeps Batches in that Project. Each Batch
    carries its full ``counts`` regardless of the ``status`` filter.
    """
    conditions = ["1=1"]
    sql_vars: dict[str, Any] = {"limit": limit, "offset": offset}
    if not scope_all:
        conditions.append("b.submitter = %(owner)s")
        sql_vars["owner"] = owner
    if status:
        conditions.append("b.id IN (SELECT batch_id FROM import_item WHERE status = %(status)s)")
        sql_vars["status"] = status
    if project_id is not None:
        conditions.append("b.project_id = %(project_id)s")
        sql_vars["project_id"] = project_id
    where = " AND ".join(conditions)

    total = (await fetch_one(f"SELECT COUNT(*) AS count FROM import_batch b WHERE {where}", sql_vars))["count"]  # type: ignore[index]
    rows = await fetch_all(
        f"SELECT b.id, b.name, b.submitter, b.submit_time, b.project_id, p.name AS project"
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


async def count_needs_review_batches() -> int:
    """How many Batches roll up to ``needs_review`` (hold an item awaiting review)."""
    return await fetch_val(
        "SELECT COUNT(DISTINCT batch_id) FROM import_item WHERE status = %(status)s",
        {"status": STATUS_NEEDS_REVIEW},
    )


def _count_needs_review_batches_sync() -> int:
    return async_bridge.run(count_needs_review_batches())


def cached_needs_review_batch_count() -> int:
    """Memcached ``needs_review`` Batch count for the admin header bubble."""
    return cache.memcache_memoize(
        _count_needs_review_batches_sync,
        "imports_needs_review_batch_count",
        timeout=dateutil.MINUTE_SECS,
    )()
