"""Times writing the Infobase data table to Parquet with DuckDB's Postgres reader, to see if Parquet can replace data.txt.gz.

    data_parquet_duckdb.py <first page> <how many pages> <readers, e.g. 1,4,8> <directory>

For each number of readers it writes the rows in a window of the table's pages (8 kB blocks, read in the order the table stores
them) to <directory>/readers-<n>/ as zstd Parquet files, the window cut into one range of pages for each reader, which a Postgres
connection of its own reads, then scans the files once to time a read. Every reader count writes the same rows. Settings come from
OL_* env vars like the other jobs'; OL_DUCKDB_* limit DuckDB as dump_tables_duckdb.py describes.
"""

import argparse
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import _init_path  # noqa: F401 Imported for its side effect of setting PYTHONPATH
import duckdb

from openlibrary.settings import load_settings
from scripts.drain_pageviews import limit_resources
from scripts.dump_tables_duckdb import attach


def write_slice(con: duckdb.DuckDBPyConnection, db: str, low: int, high: int, target: Path) -> None:
    # postgres_query sends the query to Postgres as it is. A WHERE on the attached table is checked after DuckDB has read the rows,
    # and a range of thing_ids reads pages all over the table, since rows are stored in the order they were written.
    query = f"SELECT thing_id, revision, data FROM data WHERE ctid >= ''({low},0)''::tid AND ctid < ''({high},0)''::tid"
    con.execute(f"COPY (SELECT * FROM postgres_query('{db}', '{query}')) TO '{target}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 122880)")


def main(first: int, ids: int, readers: list[int], directory: str) -> None:
    load_settings(None)
    con = duckdb.connect()
    con.execute("LOAD postgres")
    limit_resources(con)
    db = attach(con, "openlibrary")
    memory = con.execute("SELECT value FROM duckdb_settings() WHERE name = 'memory_limit'").fetchall()[0][0]
    print(f"pages {first} to {first + ids}, DuckDB's memory limit: {memory}", flush=True)
    for count in readers:
        target = Path(directory, f"readers-{count}")
        target.mkdir(parents=True, exist_ok=True)
        con.execute(f"SET threads = {count}")
        con.execute(f"SET pg_connection_limit = {count}")
        step = -(-ids // count)
        started = time.monotonic()
        with ThreadPoolExecutor(count) as pool:
            slices = [(first + i * step, min(first + (i + 1) * step, first + ids)) for i in range(count)]
            for result in [pool.submit(write_slice, con.cursor(), db, low, high, target / f"{i:03d}.parquet") for i, (low, high) in enumerate(slices)]:
                result.result()
        written = time.monotonic() - started
        files = list(target.glob("*.parquet"))
        size = sum(file.stat().st_size for file in files)
        con.execute("SET threads = 8")
        started = time.monotonic()
        rows, editions = con.execute(
            f"SELECT count(*), count(*) FILTER (WHERE data LIKE '%\"/type/edition\"%') FROM read_parquet('{target}/*.parquet')"
        ).fetchall()[0]
        scanned = time.monotonic() - started
        print(
            f"readers {count}: {rows} rows in {len(files)} files, {size / 1e9:.2f} GB, written in {written:.0f} s ({rows / written:,.0f} rows/s);"
            f" scanning them took {scanned:.0f} s ({editions} editions)",
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("first", type=int)
    parser.add_argument("ids", type=int)
    parser.add_argument("readers", help="comma-separated numbers of Postgres readers to try, one after the other")
    parser.add_argument("directory")
    args = parser.parse_args()
    main(args.first, args.ids, [int(n) for n in args.readers.split(",")], args.directory)
