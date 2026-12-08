"""Async model for Imports v1 **Projects** (``import_projects``).

A Project is an account's submission stream: unbatched submits to
``POST /api/import/patches`` group into the Project's current open Batch, and a
new Batch opens only once ``batch_cycle_seconds`` (one day default) elapses.
Every account gets a ``default`` Project on its first unbatched submit.

New-code async DB (``docs/core/database.md``), modelled on
``yearly_reading_goals``. ``config`` is written as a JSON string cast to ``jsonb``
(psycopg3 has no dict adapter) and read back as a ``dict``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, ClassVar, Final

from openlibrary.core.async_db import class_row, connection, execute, fetch_all, fetch_one
from openlibrary.utils.async_utils import async_bridge

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from psycopg import AsyncConnection

    #: Opens the Batch an unbatched submit lands in and returns its import_batch
    #: id. Runs on ``conn`` (which holds the Project's row lock), so Batch and
    #: pointer commit atomically.
    MintBatch = Callable[["ImportProject", "AsyncConnection[Any]"], Awaitable[int]]

#: Columns of ``import_projects`` every read selects, in table order.
_COLUMNS: Final = (
    "id",
    "owner",
    "name",
    "batch_cycle_seconds",
    "config",
    "current_batch_id",
    "current_cycle_started",
    "created",
    "updated",
)
_COLUMN_LIST: Final = ", ".join(_COLUMNS)


@dataclass(frozen=True, slots=True)
class ImportProject:
    """A row from the ``import_projects`` table."""

    id: int
    owner: str
    name: str
    batch_cycle_seconds: int
    config: dict
    current_batch_id: int | None
    current_cycle_started: datetime | None
    created: datetime | None
    updated: datetime | None


class ImportProjects:
    TABLENAME = "import_projects"

    #: The name of the per-account default Project (one per owner).
    DEFAULT_NAME: Final = "default"

    #: Default batch cycle: one day, in seconds.
    DEFAULT_BATCH_CYCLE_SECONDS: Final = 86400

    #: The fields update_config may set (hard-coded column identifiers, never caller input).
    _UPDATABLE: ClassVar[tuple[str, ...]] = ("name", "batch_cycle_seconds", "config")

    # --- Reads ----------------------------------------------------------------

    @classmethod
    async def get(cls, project_id: int) -> ImportProject | None:
        """Fetch one Project by id, or ``None``."""
        query = f"SELECT {_COLUMN_LIST} FROM {cls.TABLENAME} WHERE id = %(id)s"
        return await fetch_one(query, {"id": project_id}, row_factory=class_row(ImportProject))

    @classmethod
    async def get_by_owner_and_name(cls, owner: str, name: str) -> ImportProject | None:
        """Fetch ``owner``'s Project named ``name``, or ``None``."""
        query = f"SELECT {_COLUMN_LIST} FROM {cls.TABLENAME} WHERE owner = %(owner)s AND name = %(name)s"
        return await fetch_one(query, {"owner": owner, "name": name}, row_factory=class_row(ImportProject))

    @classmethod
    async def select_by_owner(cls, owner: str) -> list[ImportProject]:
        """All of ``owner``'s Projects, newest first."""
        query = f"SELECT {_COLUMN_LIST} FROM {cls.TABLENAME} WHERE owner = %(owner)s ORDER BY id DESC"
        return await fetch_all(query, {"owner": owner}, row_factory=class_row(ImportProject))

    @classmethod
    async def select_batches_by_project(cls, project_id: int) -> list[dict[str, Any]]:
        """A project's Batches, newest first -- its history, for ``GET /api/import/projects/{id}``.

        Returns plain ``import_batch`` dict rows (that table has no async model).
        """
        query = "SELECT id, name, submitter, project_id, submit_time FROM import_batch WHERE project_id = %(project_id)s ORDER BY id DESC"
        return await fetch_all(query, {"project_id": project_id})

    # --- Writes ---------------------------------------------------------------

    @classmethod
    async def create(
        cls,
        owner: str,
        name: str = DEFAULT_NAME,
        batch_cycle_seconds: int = DEFAULT_BATCH_CYCLE_SECONDS,
        config: dict | None = None,
    ) -> ImportProject:
        """Create a Project and return it.

        ``(owner, name)`` is UNIQUE -- a duplicate raises ``psycopg.errors.UniqueViolation``
        (use :meth:`get_or_create_default` for the idempotent default-project path).
        """
        query = (
            f"INSERT INTO {cls.TABLENAME} (owner, name, batch_cycle_seconds, config)"
            f" VALUES (%(owner)s, %(name)s, %(batch_cycle_seconds)s, %(config)s::jsonb)"
            f" RETURNING {_COLUMN_LIST}"
        )
        params = {
            "owner": owner,
            "name": name,
            "batch_cycle_seconds": batch_cycle_seconds,
            "config": json.dumps(config or {}),
        }
        row = await fetch_one(query, params, row_factory=class_row(ImportProject))
        assert row is not None  # INSERT ... RETURNING always yields a row
        return row

    @classmethod
    async def get_or_create_default(cls, owner: str) -> ImportProject:
        """``owner``'s default Project, creating it on first call.

        Idempotent and race-safe via ``ON CONFLICT (owner, name) DO NOTHING``; does
        not bump ``updated``.
        """
        if project := await cls.get_by_owner_and_name(owner, cls.DEFAULT_NAME):
            return project
        await execute(
            f"INSERT INTO {cls.TABLENAME} (owner, name) VALUES (%(owner)s, %(name)s) ON CONFLICT (owner, name) DO NOTHING",
            {"owner": owner, "name": cls.DEFAULT_NAME},
        )
        project = await cls.get_by_owner_and_name(owner, cls.DEFAULT_NAME)
        assert project is not None  # the row exists after the ON CONFLICT insert
        return project

    @classmethod
    async def update_config(
        cls,
        project_id: int,
        name: str | None = None,
        batch_cycle_seconds: int | None = None,
        config: dict | None = None,
    ) -> ImportProject | None:
        """Reconfigure a Project (the ``PUT`` body); returns it, or ``None`` if ``project_id`` is unknown.

        Updates only the fields passed (``None`` = unchanged) and bumps ``updated``.
        Raises ``ValueError`` if nothing was passed; a duplicate name raises
        ``psycopg.errors.UniqueViolation`` (endpoint -> 409).
        """
        set_clauses: list[str] = []
        params: dict[str, Any] = {"id": project_id}
        if name is not None:
            set_clauses.append("name = %(name)s")
            params["name"] = name
        if batch_cycle_seconds is not None:
            set_clauses.append("batch_cycle_seconds = %(batch_cycle_seconds)s")
            params["batch_cycle_seconds"] = batch_cycle_seconds
        if config is not None:
            set_clauses.append("config = %(config)s::jsonb")
            params["config"] = json.dumps(config)
        if not set_clauses:
            raise ValueError("update_config needs at least one of name, batch_cycle_seconds or config")
        set_clauses.append("updated = (current_timestamp at time zone 'utc')")

        query = f"UPDATE {cls.TABLENAME} SET {', '.join(set_clauses)} WHERE id = %(id)s RETURNING {_COLUMN_LIST}"
        return await fetch_one(query, params, row_factory=class_row(ImportProject))

    # --- Routing (P1 ``resolve_batch`` seam) ----------------------------------

    @classmethod
    async def resolve_current_batch(
        cls,
        owner: str,
        mint_batch: MintBatch,
    ) -> tuple[int, ImportProject]:
        """Route an unbatched submit to ``owner``'s default Project's open Batch; returns ``(batch_id, project)``.

        In one ``SELECT ... FOR UPDATE`` transaction (serialising concurrent
        submits for the account): reuse the Project's current Batch if still inside
        its ``batch_cycle``, else open a new one via ``mint_batch`` and point the
        Project at it. ``mint_batch(project, conn)`` creates the ``import_batch``
        row on the locked connection, so Batch, reverse link, and pointer commit
        atomically; injecting it keeps this module off the sync ``Batch`` model.
        """
        async with connection() as conn:
            # Ensure the row exists before we lock it.
            await conn.execute(
                f"INSERT INTO {cls.TABLENAME} (owner, name) VALUES (%(owner)s, %(name)s) ON CONFLICT (owner, name) DO NOTHING",
                {"owner": owner, "name": cls.DEFAULT_NAME},
            )
            cur = await conn.execute(
                f"SELECT {_COLUMN_LIST},"
                f" (current_batch_id IS NOT NULL"
                f"  AND current_cycle_started IS NOT NULL"
                f"  AND (current_timestamp at time zone 'utc') - current_cycle_started"
                f"      < make_interval(secs => batch_cycle_seconds)) AS cycle_open"
                f" FROM {cls.TABLENAME} WHERE owner = %(owner)s AND name = %(name)s FOR UPDATE",
                {"owner": owner, "name": cls.DEFAULT_NAME},
            )
            row = await cur.fetchone()
            assert row is not None  # the ON CONFLICT insert guarantees the row

            project = cls._project_from_mapping(row)
            if row["cycle_open"] and project.current_batch_id is not None:
                return project.current_batch_id, project

            batch_id = await mint_batch(project, conn)
            # Stamp the reverse link (batch history); same txn as the pointer update below.
            await conn.execute(
                "UPDATE import_batch SET project_id = %(project_id)s WHERE id = %(batch_id)s",
                {"project_id": project.id, "batch_id": batch_id},
            )
            update = await conn.execute(
                f"UPDATE {cls.TABLENAME}"
                f" SET current_batch_id = %(batch_id)s,"
                f"     current_cycle_started = (current_timestamp at time zone 'utc'),"
                f"     updated = (current_timestamp at time zone 'utc')"
                f" WHERE id = %(id)s RETURNING {_COLUMN_LIST}",
                {"batch_id": batch_id, "id": project.id},
            )
            updated_row = await update.fetchone()
            assert updated_row is not None
            return batch_id, cls._project_from_mapping(updated_row)

    @classmethod
    def resolve_current_batch_sync(
        cls,
        owner: str,
        mint_batch: MintBatch,
    ) -> tuple[int, ImportProject]:
        """Sync bridge for the legacy web.py ``resolve_batch`` caller."""
        return async_bridge.run(cls.resolve_current_batch(owner, mint_batch))

    @staticmethod
    def _project_from_mapping(row: dict[str, Any]) -> ImportProject:
        """Build an :class:`ImportProject` from a dict row (ignoring extras like ``cycle_open``)."""
        return ImportProject(**{column: row[column] for column in _COLUMNS})
