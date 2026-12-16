"""delete Patches: retire one or more existing records (#13775).

A delete Patch is ``{"op": "delete", "keys": ["/works/OL1W", "/books/OL1M"]}``. It
retires each record by saving it as ``/type/delete`` (Open Library's tombstone),
never a hard row delete. Alpha-gated and **always** ``needs_review`` — no account
is ever exempt (see :mod:`openlibrary.core.imports.policy`).
"""

import logging
from dataclasses import dataclass, field

from openlibrary.utils.request_context import site

logger = logging.getLogger("openlibrary.imports")

# Key prefixes a delete may target, by record kind.
_DELETE_PREFIXES = ("/works/", "/books/", "/authors/")


@dataclass
class DeleteResult:
    """The outcome of applying a delete Patch to the live catalog."""

    deleted: bool
    keys: list[str] = field(default_factory=list)
    message: str | None = None


def delete_keys(record: object) -> list[str]:
    """The record keys a delete Patch targets (``[]`` if it isn't a delete body)."""
    if not isinstance(record, dict):
        return []
    keys = record.get("keys")
    return [k for k in keys if isinstance(k, str)] if isinstance(keys, list) else []


def validate_delete(record: dict) -> list[str]:
    """Submit-time validation; returns human-readable errors (``[]`` = valid)."""
    keys = record.get("keys")
    if not isinstance(keys, list) or not keys:
        return ["a delete Patch must carry a non-empty `keys` list of record keys"]
    errors = []
    for key in keys:
        if not isinstance(key, str) or not key.startswith(_DELETE_PREFIXES):
            errors.append(f"{key!r}: a delete key must be a /works/, /books/ or /authors/ key")
    return errors


def apply_delete(record: dict) -> DeleteResult:
    """Retire every targeted record as ``/type/delete``, or fail if any is missing.

    Checks all keys exist first, then tombstones them in one ``save_many`` -- a single
    transaction -- so a delete is all-or-nothing: a mid-flight failure leaves no record
    half-tombstoned.
    """
    if errors := validate_delete(record):
        return DeleteResult(False, message="; ".join(errors))

    keys = delete_keys(record)
    s = site.get()
    if missing := [key for key in keys if s.get(key) is None]:
        return DeleteResult(False, message=f"no record at {', '.join(missing)}")

    s.save_many(
        [{"key": key, "type": {"key": "/type/delete"}} for key in keys],
        comment="BookWorm delete submission",
        action="delete",
    )
    logger.info("delete applied: %s", ", ".join(keys))
    return DeleteResult(True, keys=keys, message=f"deleted {len(keys)} record(s)")
