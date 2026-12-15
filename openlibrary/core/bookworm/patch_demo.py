"""A trivial v2 model exercising the second-database seam (proof of concept).

Reads and writes the ``patch`` table through ``bookworm_db``, which routes to
the ``bookworm`` database's own pool. ``catalog_key`` holds an Open Library key
as a plain string; nothing here joins to the main database.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg.rows import class_row
from psycopg.types.json import Jsonb

from openlibrary.core.async_db import bookworm_db


@dataclass
class Patch:
    id: int
    schema_id: str
    catalog_key: str | None
    record: dict[str, Any]
    created: datetime


async def add_patch(schema_id: str, record: dict[str, Any], catalog_key: str | None = None) -> int:
    """Insert one patch and return its id."""
    return await bookworm_db.fetch_val(
        "INSERT INTO patch (schema_id, catalog_key, record) VALUES (%(schema_id)s, %(catalog_key)s, %(record)s) RETURNING id",
        {"schema_id": schema_id, "catalog_key": catalog_key, "record": Jsonb(record)},
    )


async def get_patch(patch_id: int) -> Patch | None:
    """Fetch one patch by id, or None."""
    return await bookworm_db.fetch_one(
        "SELECT id, schema_id, catalog_key, record, created FROM patch WHERE id = %(id)s",
        {"id": patch_id},
        row_factory=class_row(Patch),
    )
