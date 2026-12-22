#!/usr/bin/env python
"""Dumps the small tables of the monthly data dump with DuckDB and compares them with dump_tables.py's files.

    dump_tables_duckdb.py <yyyy-mm-dd or empty for yesterday> <store> <reference store> [table ...]

DuckDB reads the tables from Postgres and writes <store>/ol_dump_<table>_<date>.txt.gz, in the dump's format.
<store> and <reference store> are directories or s3:// prefixes; the reference holds the files dump_tables.py wrote
for the same date. A table whose rows differ from its reference file fails the run. Settings come from OL_* env vars.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

import _init_path  # noqa: F401 Imported for its side effect of setting PYTHONPATH

from openlibrary.settings import load_settings
from scripts.drain_pageviews import connect
from scripts.dump_tables import SMALL_TABLES, TABLES, connection_args, parse_date

if TYPE_CHECKING:
    import duckdb

# Postgres's text COPY is tab separated with \N for NULL; its csv COPY quotes only when it must.
TEXT = {"delim": "'\\t'", "quote": "''", "escape": "''", "nullstr": "'\\N'", "header": "false"}
CSV = {"delim": "'\\t'", "header": "false"}
DIALECTS = {"reading-log": TEXT, "ratings": TEXT, "covers-metadata": TEXT, "wikidata": CSV}

# Truncating `created` to the day is a privacy precaution. `<=` the day after `upto` is `<=` the whole of `upto`.
QUERIES = {
    "reading-log": """
        SELECT
          concat('/works/OL', b.work_id, 'W'),
          CASE WHEN b.edition_id IS NULL THEN NULL ELSE concat('/books/OL', b.edition_id, 'M') END,
          s.name,
          b.created::DATE
        FROM {db}.public.bookshelves_books b
        JOIN {db}.public.bookshelves s ON b.bookshelf_id = s.id
        WHERE b.created <= DATE '{upto}' + INTERVAL 1 DAY""",
    "ratings": """
        SELECT
          concat('/works/OL', work_id, 'W'),
          CASE WHEN edition_id IS NULL THEN NULL ELSE concat('/books/OL', edition_id, 'M') END,
          rating,
          created::DATE
        FROM {db}.public.ratings
        WHERE created <= DATE '{upto}' + INTERVAL 1 DAY""",
    "covers-metadata": """
        SELECT id, width, height, created::DATE
        FROM {db}.public.cover
        WHERE created <= DATE '{upto}' + INTERVAL 1 DAY""",
    "wikidata": "SELECT * FROM {db}.public.wikidata",
}


def attach(con: duckdb.DuckDBPyConnection, database: str) -> str:
    """Attaches the Postgres database as read-only and returns its name in DuckDB."""
    args = connection_args(database)
    name = "pg_" + database
    dsn = " ".join(f"{key}={value}" for key, value in args.items() if value is not None)
    con.execute(f"ATTACH '{dsn}' AS {name} (TYPE postgres, READ_ONLY)")
    return name


def write(con: duckdb.DuckDBPyConnection, table: str, db: str, upto: date, target: str) -> None:
    query = QUERIES[table].format(db=db, upto=upto.isoformat())
    options = ", ".join(f"{key} {value}" for key, value in DIALECTS[table].items())
    con.execute(f"COPY ({query}) TO '{target}' (FORMAT csv, {options}, compression gzip)")


def compare(con: duckdb.DuckDBPyConnection, table: str, reference: str, target: str) -> tuple[int, int, int, int]:
    """Returns the rows of the reference and of the target, and how many rows each has that the other lacks."""
    options = ", ".join(f"{key}={value}" for key, value in DIALECTS[table].items())
    old, new = (f"read_csv('{path}', {options}, all_varchar=true)" for path in (reference, target))
    return con.execute(
        f"""SELECT
          (SELECT count(*) FROM {old}),
          (SELECT count(*) FROM {new}),
          (SELECT count(*) FROM (SELECT * FROM {old} EXCEPT ALL SELECT * FROM {new})),
          (SELECT count(*) FROM (SELECT * FROM {new} EXCEPT ALL SELECT * FROM {old}))"""
    ).fetchone()


def main(tables: list[str], upto: date, store: str, reference: str) -> int:
    load_settings(None)
    con = connect(store)
    con.execute("LOAD postgres")
    attached = {}
    differing = 0
    for table in tables:
        database, name = TABLES[table]
        if database not in attached:
            attached[database] = attach(con, database)
        db = attached[database]
        name = name.format(date=upto.isoformat())
        target = f"{store}/{name}"
        started = time.monotonic()
        write(con, table, db, upto, target)
        seconds = time.monotonic() - started
        old_rows, new_rows, only_old, only_new = compare(con, table, f"{reference}/{name}", target)
        verdict = "same" if not only_old and not only_new else "DIFFERENT"
        differing += verdict != "same"
        print(f"{table}: {new_rows} rows in {seconds:.1f}s; psql version {old_rows} rows; only in psql {only_old}, only in duckdb {only_new}: {verdict}")
    return 1 if differing else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("date", type=parse_date, help="dump rows created up to and including this day; empty means yesterday")
    parser.add_argument("store")
    parser.add_argument("reference")
    parser.add_argument("tables", nargs="*", choices=SMALL_TABLES, help="default: all the small ones")
    args = parser.parse_args()
    if not args.store.startswith("s3://"):
        Path(args.store).mkdir(parents=True, exist_ok=True)
    sys.exit(main(args.tables or SMALL_TABLES, args.date, args.store.rstrip("/"), args.reference.rstrip("/")))
