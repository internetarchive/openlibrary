#!/usr/bin/env python
"""Generates the monthly dump and its per-type files from the cdump with DuckDB, and compares them with oldump.py's.

    dump_duckdb.py <yyyy-mm-dd or empty for yesterday> <cdump> <store> <reference store>

The dump keeps the latest revision of each document in the cdump. <store>/ol_dump_<date>.txt.gz holds all of them
and ol_dump_<editions|authors|works|redirects|deletes|lists|other>_<date>.txt.gz one type each, as oldump.py sort, dump
and split write them: `type, key, revision, timestamp, json` separated by tabs, in no particular order. The cdump and the
stores are local paths or s3:// URLs; the reference store holds the files oldump.py wrote from the same cdump. A file
whose lines differ from its reference by more than OL_DUCKDB_MAX_DIFF_RATIO (default 0) of them fails the run.
DuckDB's resources come from the OL_DUCKDB_* variables dump_tables_duckdb.py describes.
"""

import argparse
import os
import sys
import time
from pathlib import Path

import _init_path  # noqa: F401 Imported for its side effect of setting PYTHONPATH
import duckdb

from openlibrary.utils.job_metrics import JobMetrics
from scripts.drain_pageviews import connect
from scripts.dump_tables import parse_date
from scripts.dump_tables_duckdb import DIALECTS, compare, judge, limit_resources, show, write_rows

# Documents of every other type go in "other"
TYPES = ("edition", "author", "work", "redirect", "delete", "list")


def files(upto: str) -> dict[str, str]:
    """Returns each file's name, and the condition on a line's type that selects its lines."""
    types = ", ".join(f"'/type/{t}'" for t in TYPES)
    return {
        f"ol_dump_{upto}.txt.gz": "true",
        **{f"ol_dump_{t}s_{upto}.txt.gz": f"type = '/type/{t}'" for t in TYPES},
        f"ol_dump_other_{upto}.txt.gz": f"type NOT IN ({types})",
    }


def main(upto: str, cdump: str, store: str, reference: str) -> int:
    con = connect(next((path for path in (cdump, store, reference) if path.startswith("s3://")), cdump))
    limit_resources(con)
    options, null = DIALECTS["cdump"]
    columns = "{'type': 'VARCHAR', 'key': 'VARCHAR', 'revision': 'BIGINT', 'timestamp': 'VARCHAR', 'doc': 'VARCHAR'}"
    outputs = files(upto)
    failed = []
    with JobMetrics("monthly-data-dumps-duckdb") as metrics:
        metrics.summary(date=upto)
        started = time.monotonic()
        # A table, not a view: every file reads it, and the cdump holds every revision of every document.
        con.execute(f"""
            CREATE TEMP TABLE latest AS
            SELECT * FROM read_csv('{cdump}', delim='\\t', quote='', escape='', header=false, columns={columns})
            QUALIFY row_number() OVER (PARTITION BY key ORDER BY revision DESC) = 1""")
        metrics.set("write_seconds", round(time.monotonic() - started, 1), table="latest")
        for i, (name, condition) in enumerate(outputs.items()):
            table = name.removesuffix(f"_{upto}.txt.gz")
            started = time.monotonic()
            try:
                write_rows(con.sql(f"SELECT * FROM latest WHERE {condition}"), f"{store}/{name}", options, null)
                written = time.monotonic()
                metrics.set("write_seconds", round(written - started, 1), table=table)
                old_rows, new_rows, only_old, only_new, sample_old, sample_new = compare(con, "cdump", f"{reference}/{name}", f"{store}/{name}")
                metrics.set("compare_seconds", round(time.monotonic() - written, 1), table=table)
            except duckdb.Error as e:
                print(f"{name}: FAILED: {e}")
                failed.append(name)
                continue
            metrics.set("rows", new_rows, table=table)
            verdict, fails = judge(old_rows, new_rows, only_old, only_new, float(os.environ.get("OL_DUCKDB_MAX_DIFF_RATIO", "0")))
            print(f"{name}: {new_rows} lines, oldump.py's {old_rows} lines: {verdict}")
            if only_old or only_new:
                metrics.set("differing_rows", max(only_old, only_new), table=table)
                print(f"  only in oldump.py's: {only_old}, first 5: {show(sample_old)}\n  only in duckdb's: {only_new}, first 5: {show(sample_new)}")
            if fails:
                failed.append(name)
            metrics.progress(i + 1, len(outputs))
        metrics.set("failed_tables", len(failed))
    return int(bool(failed))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("date", type=parse_date, help="the date in the file names; empty means yesterday")
    parser.add_argument("cdump")
    parser.add_argument("store")
    parser.add_argument("reference")
    args = parser.parse_args()
    if not args.store.startswith("s3://"):
        Path(args.store).mkdir(parents=True, exist_ok=True)
    sys.exit(main(args.date.isoformat(), args.cdump, args.store.rstrip("/"), args.reference.rstrip("/")))
