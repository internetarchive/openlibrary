#!/usr/bin/env python
"""Dumps the small tables of the monthly data dump with DuckDB and compares them with dump_tables.py's files.

    dump_tables_duckdb.py <yyyy-mm-dd or empty for yesterday> <store> <reference store> [table ...]

DuckDB reads the tables from Postgres and writes <store>/ol_dump_<table>_<date>.txt.gz, in the dump's format.
<store> and <reference store> are directories or s3:// prefixes; the reference holds the files dump_tables.py wrote
for the same date. A table whose rows differ from its reference file, or that fails, fails the run. Settings come
from OL_* env vars. DuckDB's resources come from OL_DUCKDB_MEMORY_LIMIT (e.g. 10GB), OL_DUCKDB_TEMP_DIRECTORY (where it
spills past that limit), OL_DUCKDB_MAX_TEMP_SIZE and OL_DUCKDB_THREADS; any left unset keeps DuckDB's default.
"""

import argparse
import os
import sys
import time
from datetime import date
from pathlib import Path

import _init_path  # noqa: F401 Imported for its side effect of setting PYTHONPATH
import duckdb

from openlibrary.settings import load_settings
from openlibrary.utils.job_metrics import JobMetrics
from scripts.drain_pageviews import connect
from scripts.dump_tables import SMALL_TABLES, TABLES, connection_args, parse_date

# How Postgres's COPY writes each table, and what it writes for NULL. Its text format has no quoting;
# its csv format quotes only what it must.
TEXT = ({"sep": "\t", "quotechar": "", "escapechar": "", "header": False}, "\\N")
CSV = ({"sep": "\t", "header": False}, "")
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
    """Attaches the Postgres database read-only and returns its name in DuckDB.

    The settings go in a secret, with bound parameters, so that DuckDB's errors do not repeat the password.
    """
    name = "pg_" + database
    fields = {"HOST": "host", "PORT": "port", "USER": "user", "PASSWORD": "password", "DATABASE": "dbname"}
    args = connection_args(database)
    given = {field: args[key] for field, key in fields.items() if args[key] is not None}
    con.execute(f"CREATE SECRET {name} (TYPE postgres, {', '.join(f'{field} ?' for field in given)})", list(given.values()))
    con.execute(f"ATTACH '' AS {name} (TYPE postgres, SECRET {name}, READ_ONLY)")
    return name


def write(con: duckdb.DuckDBPyConnection, table: str, db: str, upto: date, target: str) -> None:
    options, null = DIALECTS[table]
    con.sql(QUERIES[table].format(db=db, upto=upto.isoformat())).write_csv(target, **options, na_rep=null, compression="gzip")


def compare(con: duckdb.DuckDBPyConnection, table: str, reference: str, target: str) -> tuple[int, int, list, list]:
    """Returns the rows of the reference and of the target, and a few rows that each has and the other lacks."""
    options, null = DIALECTS[table]
    for name, path in (("old", reference), ("new", target)):
        # allow_quoted_nulls=false keeps "" (an empty string) apart from an empty field (NULL)
        con.register(name, con.read_csv(path, **options, na_values=null, all_varchar=True, allow_quoted_nulls=False))
    rows = lambda name: con.sql(f"SELECT count(*) FROM {name}").fetchall()[0][0]  # noqa: E731
    only = lambda a, b: con.sql(f"SELECT * FROM {a} EXCEPT ALL SELECT * FROM {b} LIMIT 5").fetchall()  # noqa: E731
    return rows("old"), rows("new"), only("old", "new"), only("new", "old")


def limit_resources(con: duckdb.DuckDBPyConnection) -> None:
    """DuckDB sizes itself to the machine, not to the pod, and does not count everything the process allocates."""
    for setting, var in (
        ("memory_limit", "OL_DUCKDB_MEMORY_LIMIT"),
        ("temp_directory", "OL_DUCKDB_TEMP_DIRECTORY"),
        ("max_temp_directory_size", "OL_DUCKDB_MAX_TEMP_SIZE"),
        ("threads", "OL_DUCKDB_THREADS"),
    ):
        if value := os.environ.get(var):
            con.execute(f"SET {setting} = ?", [value])
    con.execute("SET preserve_insertion_order = false")


def main(tables: list[str], upto: date, store: str, reference: str) -> int:
    load_settings(None)
    # One S3 secret serves every s3:// path, so either store can ask for it
    con = connect(store if store.startswith("s3://") else reference)
    con.execute("LOAD postgres")
    limit_resources(con)
    attached = {}
    failed = []
    with JobMetrics("monthly-data-dumps-duckdb") as metrics:
        metrics.summary(date=upto.isoformat())
        for i, table in enumerate(tables):
            database, name = TABLES[table]
            name = name.format(date=upto.isoformat())
            try:
                if database not in attached:
                    attached[database] = attach(con, database)
                started = time.monotonic()
                write(con, table, attached[database], upto, f"{store}/{name}")
                written = time.monotonic()
                metrics.set("write_seconds", round(written - started, 1), table=table)
                old_rows, new_rows, only_old, only_new = compare(con, table, f"{reference}/{name}", f"{store}/{name}")
            except duckdb.Error as e:
                print(f"{table}: FAILED: {e}")
                failed.append(table)
                continue
            metrics.set("rows", new_rows, table=table)
            same = not only_old and not only_new
            print(f"{table}: {new_rows} rows, psql version {old_rows} rows: {'same' if same else 'DIFFERENT'}")
            if not same:
                failed.append(table)
                print(f"  only in psql, first 5: {only_old}\n  only in duckdb, first 5: {only_new}")
            metrics.progress(i + 1, len(tables))
        metrics.set("failed_tables", len(failed))
    return 1 if failed else 0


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
