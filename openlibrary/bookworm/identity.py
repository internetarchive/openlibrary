"""Content-addressed dedup identity for harvested feed records (#14923).

Dedup keys on a record's ``ia_id`` -- the key of its ``import_item`` row -- which
historically was just the record's ``source_records`` entry,
``f"{provider}:{local_id}"``. That id carries no notion of *which version* of the
record it names, so dedup bought uniqueness at the cost of updates: once
``betterworldbooks:978...`` was seen, an updated upstream version with the same
provider and local id was deduped away and never re-imported.

The fix is to make the **ia_id** content-addressed by appending a short content
hash: ``f"{provider}:{local_id}:{sha}"``. Then

- an unchanged record hashes the same, keeps the same ia_id, and is deduped
  (uniqueness preserved);
- a changed record hashes differently, gets a new ia_id, and flows through as a
  new ``import_item`` row (the update is re-imported).

The sha is applied to the **ia_id only**, by the harvester as it stages records
(see :func:`openlibrary.bookworm.harvest._submit`). The record's own
``source_records`` is left as the clean ``provider:local_id`` on purpose:
``source_records`` is provenance that the catalog reads and stores on editions,
and ``add_book`` matches ``ID_MATCHED_SOURCES`` feeds (Gutenberg, Standard
Ebooks, Wikisource) on the id embedded in it -- a sha there would break that
strong-id match and bloat each edition with one ``source_records`` entry per
version. The ia_id is the import queue's dedup key; the two are distinct jobs.

The same book therefore accumulates one ``import_item`` per *content version* --
the intended version audit trail; ``add_book`` matches every version to the same
edition/work. The ``modified``/cursor pre-filter is untouched: the cursor still
decides *what to fetch*, the sha is the dedup *identity*.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

SHA_LENGTH = 12
"""Hex characters of the sha256 digest kept for the id.

12 hex chars = 48 bits of entropy. At our scale (tens of thousands of records per
feed, and a hash that only has to be unique among the *versions of one
provider:local_id*, not globally) the collision probability is negligible, and a
short hex suffix keeps the ia_id readable in logs and the ``import_item`` table.
The full 64-char digest would be exact but unwieldy for no practical gain.
"""


def content_sha(record: Mapping[str, Any]) -> str:
    """A short, stable content hash of a normalized import record.

    Hashes the record we would submit -- NOT the raw upstream bytes -- so the id
    churns in exactly the cases we want a re-import (the source changed, or we
    improved our parser) and not on upstream whitespace a reparse would discard.

    ``source_records`` is excluded from the hashed payload: it is the stable
    ``provider:local_id`` identity prefix, constant across a book's versions, so
    it contributes nothing, and leaving it out keeps the hash independent of
    where the id is formed. The payload is serialized with sorted keys and no
    insignificant whitespace, so field order can never change the hash -- two
    records that differ only in key order hash the same.
    """
    payload = {key: value for key, value in record.items() if key != "source_records"}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:SHA_LENGTH]


def content_addressed_ia_id(record: Mapping[str, Any]) -> str:
    """The dedup ``ia_id`` for a harvested record: ``provider:local_id:sha``.

    Built from the record's own ``source_records`` prefix plus a content hash, so
    an updated version is a distinct identity that re-imports rather than being
    deduped away. The single place the harvester forms the id, so OPDS and every
    non-OPDS adapter get it identically without touching their records.
    """
    base = record["source_records"][0]
    return f"{base}:{content_sha(record)}"
