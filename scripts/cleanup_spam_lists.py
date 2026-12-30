#!/usr/bin/env python3
"""
scripts/cleanup_spam_lists.py

One-time cleanup script for spam lists (issue #11905).

Scans an Open Library list data dump for spam words and marks matching
list documents as deleted. Uses the dump file instead of fetching every
list from the database, to avoid overloading site performance.

Our dump analysis found:
  - 254,050 total lists
  - 13,740 spam + zero-seed lists (high confidence)
  - Top spam: casino (1,163), pharma (1,173), phone scams (1,759)

Two-phase workflow (same pattern as scripts/migrations/fix_unicode_html_entities.py):

  Phase 1 — Scan dump, output matching keys to stdout:
      python3 scripts/cleanup_spam_lists.py --dump ol_dump_lists_latest.txt.gz > spam_keys.txt

  Phase 2 — Delete the listed records (deletes by default; pass --dry-run to preview):
      python3 scripts/cleanup_spam_lists.py --keys spam_keys.txt --config /olsystem/etc/openlibrary.yml --dry-run
      python3 scripts/cleanup_spam_lists.py --keys spam_keys.txt --config /olsystem/etc/openlibrary.yml

Use a fresh download of the 2026-11-30 dump for Phase 1. Review a sample of
the resulting keys before running Phase 2.
"""

import argparse
import gzip
import json
import re
import sys

import _init_path  # noqa: F401 Imported for its side effect of setting PYTHONPATH
import web

from openlibrary.accounts import RunAs
from openlibrary.core import cache
from openlibrary.core.lists.model import patron_showcase_cache_key
from openlibrary.plugins.openlibrary.lists import evict_user_lists
from openlibrary.plugins.upstream.spamcheck import get_spam_words
from openlibrary.setup import setup_for_script
from openlibrary.utils.request_context import site

DEFAULT_CONFIG_PATH = "/olsystem/etc/openlibrary.yml"


def process_dump(dump_path: str, spam_words: list[str]) -> None:
    """Phase 1: scan a gzipped OL list dump and print keys of spam entries.

    The dump format is tab-separated with the key in column 2 (index 1)
    and the JSON body in column 5 (index 4). Only spam matches with no seeds
    are emitted.

    Args:
        dump_path: Path to the gzipped dump file (e.g. ol_dump_lists_latest.txt.gz).
        spam_words: List of regex patterns from the spamwords store.
    """
    compiled_spam_words = []
    for word in spam_words:
        try:
            compiled_spam_words.append(re.compile(word, re.IGNORECASE))
        except re.error as error:
            raise ValueError(f"Invalid spam-word regex {word!r}: {error}") from error
    with gzip.open(dump_path, "rt", encoding="utf-8") as f:
        for line_number, line in enumerate(f, start=1):
            parts = line.strip().split("\t")
            if len(parts) < 5:
                continue

            key = parts[1]
            raw_json = parts[4]
            if not any(pattern.search(raw_json) for pattern in compiled_spam_words):
                continue

            try:
                record = json.loads(raw_json)
            except json.JSONDecodeError as error:
                raise ValueError(f"Invalid JSON in dump at line {line_number}") from error

            if not isinstance(record, dict):
                raise ValueError(f"Expected a list record in dump at line {line_number}")
            seeds = record.get("seeds", [])
            if not isinstance(seeds, list):
                raise ValueError(f"Expected list seeds in dump at line {line_number}")

            if not seeds:
                print(key)


LIST_KEY_PATTERN = re.compile(r"^/people/[^/]+/lists/OL\d+L$")


def delete_list(key: str) -> None:
    """Mark a list as deleted, attributed to ImportBot.

    Raises ValueError if the key does not match the expected list key pattern
    (/people/<username>/lists/OL<id>L), guarding against accidental deletion of
    non-list records caused by a hand-edited keys file or dump-parsing bug.
    """
    if not LIST_KEY_PATTERN.fullmatch(key):
        raise ValueError(f"Refusing to delete non-list key: {key!r}")
    doc = {"key": key, "type": {"key": "/type/delete"}}
    web.ctx.ip = web.ctx.ip or "127.0.0.1"
    cache.shared_cache().delete(patron_showcase_cache_key(key))
    with RunAs("ImportBot"):
        site.get().save(doc, action="delete-list", comment="Delete suspected spam list")
    evict_user_lists(key.rsplit("/lists/", 1)[0])


def delete_spam_lists(keys_path: str, config_path: str, dry_run: bool = True) -> None:
    """Phase 2: read keys from file and delete each matching list.

    Args:
        keys_path: Path to a file of OL list keys, one per line (output of Phase 1).
        config_path: Path to the openlibrary.yml config file.
        dry_run: If True, print what would be deleted without making changes.
    """
    setup_for_script(config_path)

    with open(keys_path) as f:
        keys = [line.strip() for line in f if line.strip()]

    if not keys:
        print("No keys to process.", file=sys.stderr)
        return

    if dry_run:
        print("[DRY RUN] No changes will be made. Remove --dry-run to delete.", file=sys.stderr)

    print(f"Processing {len(keys)} keys...", file=sys.stderr)

    for key in keys:
        if dry_run:
            print(f"  [DRY RUN] Would delete: {key}")
        else:
            print(f"  Deleting: {key}")
            delete_list(key)

    if dry_run:
        print("\nDry run complete. Remove --dry-run to perform actual deletions.", file=sys.stderr)
    else:
        print(
            "Done. Re-run the Solr indexer to remove deleted lists from search results.",
            file=sys.stderr,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Scan an OL list dump for spam and delete matching records.")

    parser.add_argument(
        "--dump",
        help="Path to gzipped list dump file (Phase 1: outputs spam keys to stdout)",
    )
    parser.add_argument(
        "--keys",
        help="Path to keys file from Phase 1 (Phase 2: deletes the listed records)",
    )
    parser.add_argument(
        "--config",
        default=DEFAULT_CONFIG_PATH,
        help="Path to openlibrary.yml config file (required for Phase 2)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview what would be deleted without making changes (Phase 2 only)",
    )

    args = parser.parse_args()

    if args.dump:
        # Phase 1: scan dump — needs spam words from the live site
        setup_for_script(args.config)
        spam_words = get_spam_words()
        if not spam_words:
            print("No spam words configured. Exiting.", file=sys.stderr)
            sys.exit(1)
        print(f"Scanning dump with {len(spam_words)} spam words...", file=sys.stderr)
        process_dump(args.dump, spam_words)
    elif args.keys:
        # Phase 2: delete records listed in the keys file
        delete_spam_lists(args.keys, args.config, dry_run=args.dry_run)
    else:
        parser.error("Either --dump or --keys is required.")


if __name__ == "__main__":
    main()
