#!/usr/bin/env python3
"""
Remove malformed author-role entries from existing work records.

The script reads the latest raw database revisions because normal Open
Library reads apply a compatibility filter that hides these entries.

Dry-run is the default. Pass --apply to save cleaned revisions as ImportBot.

Examples:
    python -m scripts.migrations.cleanup_empty_work_authors
    python -m scripts.migrations.cleanup_empty_work_authors --key /works/OL123W
    python -m scripts.migrations.cleanup_empty_work_authors --apply

Run during a quiet window to avoid overlapping edits to affected works.
"""

import argparse
import json
from typing import Any

import web

from openlibrary.accounts import RunAs
from openlibrary.core import db
from openlibrary.setup import setup_for_script
from openlibrary.utils.request_context import site
from scripts.utils.graceful_shutdown import init_signal_handler, was_shutdown_requested

DEFAULT_CONFIG_PATH = "/olsystem/etc/openlibrary.yml"
DEFAULT_BATCH_SIZE = 100

COMMENT = "Remove malformed work author entries"
ACTION = "cleanup-empty-work-authors"


def has_author_key(entry: Any) -> bool:
    """Match the author-entry shape retained by the existing read-time filter."""
    return isinstance(entry, dict) and isinstance(entry.get("author"), dict) and "key" in entry["author"]


def clean_work_authors(document: dict[str, Any]) -> bool:
    """
    Remove author entries without author.key.

    Preserve valid entries and their order. Remove the authors property
    entirely when no valid entries remain.

    Return True only when the document was changed.
    """
    authors = document.get("authors")
    if not isinstance(authors, list) or not authors:
        return False

    valid_authors = [entry for entry in authors if has_author_key(entry)]
    if len(valid_authors) == len(authors):
        return False

    if valid_authors:
        document["authors"] = valid_authors
    else:
        document.pop("authors", None)

    return True


def find_candidate_batch(
    oldb: Any,
    last_id: int,
    batch_size: int,
    keys: list[str] | None = None,
) -> list[Any]:
    """
    Return a keyset-paginated batch of works with malformed author entries.

    The JSON check is against data.data at thing.latest_revision, not the
    compatibility-filtered Infobase read path.
    """
    key_filter = "AND t.key IN $keys" if keys else ""

    query = f"""
        SELECT t.id, t.key
        FROM thing AS t
        JOIN data AS d
          ON d.thing_id = t.id
         AND d.revision = t.latest_revision
        WHERE t.id > $last_id
          AND t.type = (
              SELECT id FROM thing WHERE key = '/type/work'
          )
          AND jsonb_typeof(d.data::jsonb -> 'authors') = 'array'
          AND EXISTS (
              SELECT 1
              FROM jsonb_array_elements(
                  CASE
                      WHEN jsonb_typeof(d.data::jsonb -> 'authors') = 'array'
                      THEN d.data::jsonb -> 'authors'
                      ELSE '[]'::jsonb
                  END
              ) AS author_entries(entry)
              WHERE jsonb_typeof(author_entries.entry) IS DISTINCT FROM 'object'
                 OR jsonb_typeof(author_entries.entry -> 'author') IS DISTINCT FROM 'object'
                 OR NOT ((author_entries.entry -> 'author') ? 'key')
          )
          {key_filter}
        ORDER BY t.id
        LIMIT $batch_size
    """

    params: dict[str, Any] = {
        "last_id": last_id,
        "batch_size": batch_size,
    }
    if keys:
        params["keys"] = keys

    return list(oldb.query(query, vars=params))


def fetch_current_documents(oldb: Any, keys: list[str]) -> list[dict[str, Any]]:
    """
    Fetch the latest raw stored documents for a batch of work keys.

    This deliberately bypasses site.get(), whose read-time compatibility
    filter would hide the entries being cleaned.
    """
    if not keys:
        return []

    query = """
        SELECT t.key, d.data
        FROM thing AS t
        JOIN data AS d
          ON d.thing_id = t.id
         AND d.revision = t.latest_revision
        WHERE t.type = (
            SELECT id FROM thing WHERE key = '/type/work'
        )
          AND t.key IN $keys
        ORDER BY t.id
    """

    rows = oldb.query(query, vars={"keys": keys})
    documents = []

    for row in rows:
        document = json.loads(row.data)
        if not isinstance(document, dict):
            raise ValueError(f"Stored work {row.key} is not a JSON object")
        if document.get("key") != row.key:
            raise ValueError(f"Stored key mismatch while reading {row.key}")
        doc_type = document.get("type")
        if not isinstance(doc_type, dict) or doc_type.get("key") != "/type/work":
            raise ValueError(f"Expected a work document for {row.key}")
        documents.append(document)

    return documents


def save_documents(documents: list[dict[str, Any]]) -> None:
    """Save one batch through Infobase, attributed to ImportBot."""
    if not documents:
        return

    web.ctx.ip = web.ctx.get("ip") or "127.0.0.1"

    with RunAs("ImportBot"):
        saved = site.get().save_many(
            documents,
            comment=COMMENT,
            action=ACTION,
        )

    if len(saved) != len(documents):
        raise RuntimeError(f"Expected {len(documents)} saved works, got {len(saved)}")


def run_cleanup(
    *,
    apply: bool = False,
    batch_size: int = DEFAULT_BATCH_SIZE,
    keys: list[str] | None = None,
) -> dict[str, int]:
    """Scan affected works in batches and optionally save their cleaned revisions."""
    if batch_size < 1:
        raise ValueError("batch_size must be positive")

    oldb = db.get_db()
    last_id = 0
    batch_number = 0
    candidate_count = 0
    would_update = 0
    updated = 0

    mode = "APPLY" if apply else "DRY RUN"
    print(f"Mode: {mode}")
    print(f"Batch size: {batch_size}")
    if keys:
        print(f"Restricted to {len(keys)} specified work key(s)")
    else:
        print("Scope: all works")

    while not was_shutdown_requested():
        candidates = find_candidate_batch(oldb, last_id, batch_size, keys)
        if not candidates:
            break

        last_id = int(candidates[-1].id)
        candidate_count += len(candidates)
        batch_number += 1

        candidate_keys = [row.key for row in candidates]

        # Re-read the latest raw revisions immediately before preparing writes.
        documents = fetch_current_documents(oldb, candidate_keys)
        changed = [doc for doc in documents if clean_work_authors(doc)]
        would_update += len(changed)

        if was_shutdown_requested():
            break

        if apply and changed:
            save_documents(changed)
            updated += len(changed)

        result = f"would clean {len(changed)}" if not apply else f"saved {len(changed)}"
        print(f"Batch {batch_number}: {len(candidates)} candidate(s), {result}")

    print()
    print(f"Candidate works found: {candidate_count}")
    print(f"Works requiring cleanup: {would_update}")
    if apply:
        print(f"Works saved: {updated}")
    else:
        print("No records were saved. Pass --apply to perform the cleanup.")

    if was_shutdown_requested():
        print("Stopped after the current batch because shutdown was requested.")

    return {
        "candidate_works": candidate_count,
        "would_update": would_update,
        "updated": updated,
        "batches": batch_number,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "-c",
        "--config",
        default=DEFAULT_CONFIG_PATH,
        help="Path to openlibrary.yml",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Save cleaned revisions. Without this flag, no records are modified.",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=f"Number of works per batch (default: {DEFAULT_BATCH_SIZE})",
    )
    parser.add_argument(
        "--key",
        action="append",
        metavar="WORK_KEY",
        help="Restrict the run to a work key; may be repeated for a local smoke test.",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    if args.batch_size < 1:
        parser.error("--batch-size must be positive")

    if args.key and any(not key.startswith("/works/") for key in args.key):
        parser.error("Every --key value must be a /works/ key")

    keys = list(dict.fromkeys(args.key)) if args.key else None

    setup_for_script(args.config)
    init_signal_handler()

    run_cleanup(
        apply=args.apply,
        batch_size=args.batch_size,
        keys=keys,
    )


if __name__ == "__main__":
    main()
