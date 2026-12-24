#!/usr/bin/env python
"""Writes the Infobase data table to Parquet files in the dumps bucket, read from Postgres in parallel.

    data_parquet.py <s3:// prefix to write to> [--pages N] [--columns]

The table's pages (8 kB blocks, `ctid`) are cut into ranges of PAGES_PER_FILE; each range is read in storage order, which is
how Postgres reads fastest, by a connection of its own into <prefix>/part-NNNNN.parquet, with `thing_id`, `revision` and `data`
(the document, as the database has it) for each row. --columns adds `key` (as the cdump names it), `type` and `timestamp` (the
document's last_modified, as the cdump has it), which dump_duckdb.py reads instead of every document to find each key's latest
revision. The last range has no upper bound, so rows written into new pages while the dump runs are still read. OL_DUCKDB_READERS
(default 6) ranges are read at a time. A range whose file is already there is skipped, so a run that failed is picked up again.
--pages N stops after the table's first N pages, to test the stages after it.

The connections do not share a snapshot. Revisions of a document are separate rows that are never changed, so a row can only be
missed or read twice if Postgres moves it while the dump runs; a reader of the files should take each (thing_id, revision) once.
Settings come from OL_* env vars like the other jobs'; OL_DUCKDB_* limit DuckDB as dump_tables_duckdb.py describes.
"""

import argparse
import os
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import _init_path  # noqa: F401 Imported for its side effect of setting PYTHONPATH

from openlibrary.settings import load_settings
from openlibrary.utils.job_metrics import JobMetrics
from scripts.cdump_duckdb import normalized_key
from scripts.drain_pageviews import connect
from scripts.dump_tables_duckdb import attach, limit_resources

if TYPE_CHECKING:
    import duckdb

PAGES_PER_FILE = 250_000


def page_ranges(pages: int, per_file: int = PAGES_PER_FILE, open_ended: bool = True) -> list[tuple[int, int | None]]:
    """Returns the (first page, page after the last) ranges of a table of `pages` pages; the last has no end if `open_ended`."""
    starts = range(0, max(pages, 1), per_file)
    ranges: list[tuple[int, int | None]] = [(start, min(start + per_file, pages)) for start in starts]
    if open_ended:
        ranges[-1] = (ranges[-1][0], None)
    return ranges


def part_name(prefix: str, index: int) -> str:
    return f"{prefix}/part-{index:05d}.parquet"


def pending_ranges(ranges: list[tuple[int, int | None]], prefix: str, written: set[str]) -> list[tuple[int, int, int | None]]:
    """Returns the (file number, first page, end) of the ranges whose file is not among the `written` paths.

    Files are told apart by name, so it does not matter how the listing spells the prefix.
    """
    names = {path.rsplit("/", 1)[-1] for path in written}
    return [(i, first, end) for i, (first, end) in enumerate(ranges) if part_name(prefix, i).rsplit("/", 1)[-1] not in names]


def with_columns(rows: str) -> str:
    """Returns SQL for the `rows` (thing_id, revision, data) with the columns --columns adds."""
    return f"""SELECT thing_id, revision, {normalized_key("json_extract_string(data, '$.key')")} AS key,
        json_extract_string(data, '$.type.key') AS type,
        replace(json_extract_string(data, '$.last_modified.value'), ' ', 'T') AS timestamp, data
      FROM ({rows})"""


def write_range(con: duckdb.DuckDBPyConnection, db: str, first: int, end: int | None, target: str, columns: bool = False) -> None:
    # postgres_query sends the query to Postgres as it is; a WHERE on the attached table is checked after DuckDB has read the rows
    upper = f" AND ctid < ''({end},0)''::tid" if end is not None else ""
    query = f"SELECT thing_id, revision, data FROM data WHERE ctid >= ''({first},0)''::tid{upper}"
    rows = f"SELECT * FROM postgres_query('{db}', '{query}')"
    con.execute(f"COPY ({with_columns(rows) if columns else rows}) TO '{target}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 122880)")


def main(prefix: str, pages_limit: int, columns: bool = False) -> None:
    load_settings(None)
    con = connect(prefix)
    con.execute("LOAD postgres")
    limit_resources(con)
    db = attach(con, "openlibrary")
    readers = int(os.environ.get("OL_DUCKDB_READERS", "6"))
    con.execute(f"SET pg_connection_limit = {readers}")
    pages = con.execute(f"SELECT * FROM postgres_query('{db}', 'SELECT pg_relation_size(''data'') / 8192')").fetchall()[0][0]
    ranges = page_ranges(min(pages, pages_limit) if pages_limit else pages, open_ended=not pages_limit)
    done = {file for (file,) in con.execute("SELECT file FROM glob(?)", [f"{prefix}/part-*.parquet"]).fetchall()}
    todo = pending_ranges(ranges, prefix, done)
    print(f"{pages} pages in {len(ranges)} files, {len(ranges) - len(todo)} already written, {readers} readers", flush=True)
    started = time.monotonic()
    with JobMetrics("monthly-data-dumps-duckdb") as metrics:
        with ThreadPoolExecutor(readers) as pool:
            futures = [pool.submit(write_range, con.cursor(), db, first, end, part_name(prefix, i), columns) for i, first, end in todo]
            for count, future in enumerate(futures, 1):
                future.result()
                metrics.progress(len(ranges) - len(todo) + count, len(ranges))
        rows = con.execute("SELECT count(*) FROM read_parquet(?)", [f"{prefix}/part-*.parquet"]).fetchall()[0][0]
        metrics.set("write_seconds", round(time.monotonic() - started, 1), table="data-parquet")
        metrics.set("rows", rows, table="data-parquet")
    print(f"{rows} rows in {time.monotonic() - started:.0f} s", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("prefix", help="the s3:// prefix of the files")
    parser.add_argument("--pages", type=int, default=0, help="read only the table's first N pages; 0 means all")
    parser.add_argument("--columns", action="store_true", help="also write each document's key, type and timestamp as columns")
    args = parser.parse_args()
    main(args.prefix.rstrip("/"), args.pages, args.columns)
