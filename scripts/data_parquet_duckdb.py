#!/usr/bin/env python
"""Times writing the Infobase data table to Parquet with DuckDB's Postgres reader, to see if Parquet can replace data.txt.gz.

    data_parquet_duckdb.py <rows, 0 for all> <readers, e.g. 1,4,8> <directory>

For each number of readers it writes the first <rows> rows of `data` (thing_id, revision, data) to <directory>/readers-<n>/
as zstd Parquet files, one per thread, then scans the files once to time a read. Postgres sees one connection per reader.
Settings come from OL_* env vars like the other jobs'; OL_DUCKDB_* limit DuckDB as dump_tables_duckdb.py describes.
"""

import argparse
import time
from pathlib import Path

import _init_path  # noqa: F401 Imported for its side effect of setting PYTHONPATH
import duckdb

from openlibrary.settings import load_settings
from scripts.dump_tables_duckdb import attach, limit_resources


def main(rows: int, readers: list[int], directory: str) -> None:
    load_settings(None)
    con = duckdb.connect()
    con.execute("LOAD postgres")
    limit_resources(con)
    db = attach(con, "openlibrary")
    memory = con.execute("SELECT value FROM duckdb_settings() WHERE name = 'memory_limit'").fetchall()[0][0]
    print(f"rows: {rows or 'all'}, DuckDB's memory limit: {memory}")
    for count in readers:
        target = Path(directory, f"readers-{count}")
        target.parent.mkdir(parents=True, exist_ok=True)
        con.execute(f"SET threads = {count}")
        con.execute(f"SET pg_connection_limit = {count}")
        limit = f"LIMIT {rows}" if rows else ""
        started = time.monotonic()
        con.execute(
            f"""COPY (SELECT thing_id, revision, data FROM {db}.public.data {limit})
            TO '{target}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 122880, PER_THREAD_OUTPUT true)"""
        )
        written = time.monotonic() - started
        files = list(target.glob("*.parquet"))
        size = sum(file.stat().st_size for file in files)
        con.execute("SET threads = 8")
        started = time.monotonic()
        edition_rows = con.execute(f"SELECT count(*) FROM read_parquet('{target}/*.parquet') WHERE data LIKE '%\"/type/edition\"%'").fetchall()[0][0]
        scanned = time.monotonic() - started
        print(
            f"readers {count}: wrote {len(files)} files, {size / 1e9:.2f} GB in {written:.0f} s"
            f" ({(rows or 0) / written:,.0f} rows/s); scanning them for editions took {scanned:.0f} s ({edition_rows} rows)",
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("rows", type=int)
    parser.add_argument("readers", help="comma-separated numbers of Postgres readers to try, one after the other")
    parser.add_argument("directory")
    args = parser.parse_args()
    main(args.rows, [int(n) for n in args.readers.split(",")], args.directory)
