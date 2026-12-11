#!/usr/bin/env python3
"""Scrub embedded credentials from stored acquisition hrefs (#14974).

Background
----------
A feed authenticates over the wire with an ``Authorization`` header, never by
putting its key in a link (``openlibrary/bookworm/harvest.py``). But nothing
*stopped* a malformed or hostile feed from handing us ``https://KEY@host/..``,
and until #14974 neither ingest (``bookworm/opds.py::build_acquisitions``) nor
serve (``core/acquisitions.py::_is_safe_url``) stripped userinfo from an href.
Such a row would republish the credential to every patron through
``/search.json`` and OPDS.

Those guards are now in place for *new* rows and withhold *old* ones on the way
out. This script is the third leg: it finds and scrubs any credential already
at rest, in both the ``acquisitions`` table and the staged ``import_item``
records that have not yet been turned into acquisitions.

Expected real-world hit count is **zero** (Standard Ebooks is not an active
acquisitions-writing feed and its public hrefs are credential-free). The point
of the script is to *prove* that against production, and to be ready if it ever
isn't.

Usage
-----
Dry run (the default -- reports counts + REDACTED samples, changes nothing)::

    PYTHONPATH="/openlibrary" python3 scripts/remediate_acquisition_credentials.py /olsystem/etc/openlibrary.yml

Apply the scrub in place::

    PYTHONPATH="/openlibrary" python3 scripts/remediate_acquisition_credentials.py /olsystem/etc/openlibrary.yml --apply

SECURITY: this script NEVER prints a secret. Sample URLs are redacted (the
``user:pass@`` is replaced with ``***@``) before they are shown, and a value
passed via ``--key`` is only ever used for an equality/containment *test*; it is
never echoed.
"""

from __future__ import annotations

import argparse
import json
import logging
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import _init_path  # noqa: F401 Imported for its side effect of setting PYTHONPATH

from openlibrary.bookworm.opds import _strip_credentials
from openlibrary.config import load_config
from openlibrary.core.db import get_db

logger = logging.getLogger("openlibrary.scripts.remediate_acquisition_credentials")

#: Keys whose string value is an href we must keep credential-free.
URL_KEYS = ("url", "source_url", "href")


def _redact(href: str) -> str:
    """``href`` with any ``user:pass@`` replaced by ``***@`` -- safe to log.

    Never returns the secret; used only for human-readable samples.
    """
    try:
        split = urlsplit(href)
    except ValueError:
        return "(unparsable url)"
    if "@" not in split.netloc:
        return href
    host = split.netloc.rsplit("@", 1)[1]
    return urlunsplit(split._replace(netloc=f"***@{host}"))


def scrub_tree(node: Any, samples: list[str], key_literal: str | None) -> tuple[Any, int]:
    """Return ``(scrubbed_node, n)`` -- a copy with userinfo removed from every
    href, and the number of hrefs changed.

    Walks nested dicts and lists. An href under a :data:`URL_KEYS` key whose
    netloc carries userinfo is scrubbed via the shared ingest helper, so this
    stays consistent with what new rows get. A ``key_literal`` (from ``--key``)
    that appears anywhere in a *scrubbed* href is still reported: a secret in a
    query parameter cannot be safely auto-stripped and needs a human.
    """
    changed = 0
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for key, value in node.items():
            if key in URL_KEYS and isinstance(value, str) and value:
                clean = _strip_credentials(value)
                if clean is not None and clean != value:
                    changed += 1
                    if len(samples) < 20:
                        samples.append(_redact(value))
                    value = clean
                if key_literal and clean and key_literal in clean:
                    logger.warning("href still contains the key literal after userinfo scrub (manual review needed): %s", _redact(clean))
            else:
                value, sub = scrub_tree(value, samples, key_literal)
                changed += sub
            out[key] = value
        return out, changed
    if isinstance(node, list):
        out_list = []
        for item in node:
            item, sub = scrub_tree(item, samples, key_literal)
            changed += sub
            out_list.append(item)
        return out_list, changed
    return node, changed


def _remediate_table(db, table: str, id_col: str, data_col: str, apply: bool, key_literal: str | None) -> dict[str, int]:
    """Scan one ``(table, data_col)`` jsonb column and scrub it.

    Matches the module's existing synchronous ``db`` pattern (as
    ``core/acquisitions.py`` and ``core/imports.py`` do) rather than the async
    pool: this is a one-shot maintenance script, not request-path code.
    """
    rows_scanned = rows_with_credentials = hrefs_scrubbed = 0
    samples: list[str] = []
    rows = db.query(f"SELECT {id_col} AS rid, {data_col} AS data FROM {table} WHERE {data_col} IS NOT NULL")
    for row in rows:
        rows_scanned += 1
        raw = row.data
        if raw is None:
            continue
        # jsonb may arrive already decoded (psycopg) or as text (sqlite); be tolerant.
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
            except ValueError, TypeError:
                continue
        else:
            parsed = raw
        scrubbed, changed = scrub_tree(parsed, samples, key_literal)
        if not changed:
            continue
        rows_with_credentials += 1
        hrefs_scrubbed += changed
        if apply:
            db.query(
                f"UPDATE {table} SET {data_col} = $data WHERE {id_col} = $rid",
                vars={"data": json.dumps(scrubbed), "rid": row.rid},
            )
    verb = "scrubbed" if apply else "would scrub"
    logger.info(
        "%s: %d rows scanned, %d with embedded credentials, %d hrefs %s",
        table,
        rows_scanned,
        rows_with_credentials,
        hrefs_scrubbed,
        verb,
    )
    for sample in samples:
        logger.info("  sample (REDACTED): %s", sample)
    return {"scanned": rows_scanned, "rows_with_credentials": rows_with_credentials, "hrefs": hrefs_scrubbed}


def remediate(apply: bool = False, key_literal: str | None = None) -> dict[str, dict[str, int]]:
    """Scan + optionally scrub both stores; return per-store counts."""
    db = get_db()
    result = {
        "acquisitions": _remediate_table(db, "acquisitions", "id", "data", apply, key_literal),
        "import_item": _remediate_table(db, "import_item", "id", "data", apply, key_literal),
    }
    total = sum(store["rows_with_credentials"] for store in result.values())
    if total == 0:
        logger.info("No embedded credentials found. Nothing to remediate.")
    elif not apply:
        logger.info("Dry run only -- re-run with --apply to scrub the %d affected row(s).", total)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Scrub embedded credentials from stored acquisition hrefs (#14974).")
    parser.add_argument("ol_config", help="Path to openlibrary.yml")
    parser.add_argument("--apply", action="store_true", help="Scrub in place (default is a dry run).")
    parser.add_argument(
        "--key",
        default=None,
        help="A known secret value to additionally flag if it survives userinfo scrubbing (e.g. in a query string). Reported, never printed.",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    load_config(args.ol_config)
    remediate(apply=args.apply, key_literal=args.key)


if __name__ == "__main__":
    main()
