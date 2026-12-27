#!/usr/bin/env python
"""Generates the monthly complete dump (cdump) with DuckDB and compares it with the one oldump.py wrote.

    cdump_duckdb.py <yyyy-mm-dd or empty for yesterday> <data table dump> <cdump to write> [<reference cdump>] [--max-lines N] [--compare-only]

The data table dump is the gzip file `copy data to stdout` made or, if its path ends in `/`, the Parquet files data_parquet.py wrote
there. The cdump holds one line per revision of each document, as `type, key, revision, timestamp, json` separated by tabs, with the
same changes to the documents as openlibrary/data/dump.py makes. The paths are local or s3:// URLs. The run fails if more than
OL_DUCKDB_MAX_DIFF_RATIO (default 0) of the lines differ from the reference, which is the cdump oldump.py made from the same data
table dump.
DuckDB's resources come from the OL_DUCKDB_* variables dump_tables_duckdb.py describes. OL_DUCKDB_FILES_AT_ONCE (default 3) is how many
Parquet files are made at the same time; each needs the memory one needs alone (about 10 GB), and one keeps only a few threads busy.
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING

import _init_path  # noqa: F401 Imported for its side effect of setting PYTHONPATH

from openlibrary.utils.job_metrics import JobMetrics
from scripts.drain_pageviews import connect
from scripts.dump_tables import parse_date, rclone_command, remote
from scripts.dump_tables_duckdb import (
    DIALECTS,
    compare,
    finished_chunks,
    judge,
    limit_resources,
    publish,
    publish_saved,
    read_chunks,
    save_chunk,
    show,
)

# Postgres's text format escapes backslash, newline, carriage return and tab; the backslash is
# swapped out first so that an escaped backslash followed by `n` is not read as an escaped newline.
UNESCAPE = r"""replace(replace(replace(replace(replace(doc, '\\', chr(1)), '\n', chr(10)), '\r', chr(13)), '\t', chr(9)), chr(1), '\')"""

# The old key prefixes become the current ones in every "key" of a document, and
# datetimes get a T where the database has a space. The documents are written
# with ", " and ": " separators and each "key" is followed by its value, so these patterns cannot match inside a string,
# where the quotes are escaped.
REWRITES = (
    ('"key": "/l/', '"key": "/languages/'),
    ('"key": "/a/', '"key": "/authors/'),
    ('"key": "/b/', '"key": "/books/'),
    ('"key": "/user/', '"key": "/people/'),
)
DATETIME_SPACE = (
    ('("type": "/type/datetime", "value": "[^" ]*) ', r"\1T"),
    ('("value": "[^" ]*) ([^"]*", "type": "/type/datetime")', r"\1T\2"),
)

if TYPE_CHECKING:
    import duckdb

OBSOLETE = r"^(/b/|/scan|/old/)"


def is_parquet(path: str) -> bool:
    """Tells a directory (ending in /) or a file of the Parquet files data_parquet.py writes from the gzip file `copy data to stdout` made."""
    return path.endswith(("/", ".parquet"))


def parquet_files(con: duckdb.DuckDBPyConnection, directory: str) -> list[str]:
    """Returns the Parquet files in the directory, in the order they are numbered."""
    return sorted(file for (file,) in con.execute("SELECT file FROM glob(?)", [f"{directory}part-*.parquet"]).fetchall())


def read_data(path: str, max_lines: int = 0, only: str | None = None) -> str:
    """Returns SQL for the data table dump's documents, with their text unescaped; `only` names a table of (thing_id, revision) to keep."""
    if is_parquet(path):
        # Parquet holds the text as the database has it, not escaped as COPY writes it
        files = f"{path}part-*.parquet" if path.endswith("/") else path
        keep = f" SEMI JOIN {only} USING (thing_id, revision)" if only else ""
        return f"SELECT data AS doc FROM read_parquet('{files}'){keep}" + (f" LIMIT {max_lines}" if max_lines else "")
    columns = "{'thing_id': 'VARCHAR', 'revision': 'VARCHAR', 'doc': 'VARCHAR'}"
    source = f"SELECT doc FROM read_csv('{path}', delim='\\t', quote='', escape='', header=false, auto_detect=false, max_line_size=33554432, columns={columns})"
    return f"SELECT {UNESCAPE} AS doc FROM ({source})"


def normalized_key(k: str) -> str:
    """Returns SQL for the key the cdump gives a document whose JSON `key` is the SQL expression `k`."""
    return f"""CASE
        WHEN ({k}) LIKE '/l/%' THEN '/languages/' || ({k})[4:]
        WHEN ({k}) LIKE '/a/%' THEN '/authors/' || ({k})[4:]
        WHEN ({k}) LIKE '/b/%' THEN '/books/' || ({k})[4:]
        WHEN ({k}) LIKE '/user/%' THEN '/people/' || ({k})[7:]
        ELSE ({k}) END"""


def wanted(upto: str) -> str:
    """Returns SQL for the cdump's rows, from columns `key` (as normalized_key makes it) and `timestamp`."""
    return f"""(key NOT LIKE '/people/%' OR regexp_matches(key, '^/people/[^/]+/lists/OL[0-9]+L$'))
          AND key NOT LIKE '/admin/%'
          AND NOT regexp_matches(key, '{OBSOLETE}')
          AND key LIKE '/%'
          AND timestamp < '{upto}Z'"""


def cdump_query(path: str, upto: str, max_lines: int = 0, only: str | None = None) -> str:
    """Returns SQL for the cdump's lines."""
    # The documents carry the row's `id` at the top level, which the cdump leaves out. It sits first, last or between keys.
    rewritten = """CASE WHEN id IS NULL THEN doc
        ELSE replace(replace(doc, ', "id": ' || id, ''), '{"id": ' || id || ', ', '{') END"""
    for pattern, replacement in (*REWRITES, *DATETIME_SPACE):
        rewritten = f"regexp_replace({rewritten}, '{pattern}', '{replacement}', 'g')"
    return f"""
        WITH docs AS (
          SELECT doc,
            json_extract(doc, '$.id')::VARCHAR AS id,
            json_extract_string(doc, '$.key') AS k,
            json_extract_string(doc, '$.type.key') AS type,
            json_extract(doc, '$.revision')::BIGINT AS revision,
            replace(json_extract_string(doc, '$.last_modified.value'), ' ', 'T') AS timestamp
          FROM ({read_data(path, max_lines, only)})
        ), keyed AS (SELECT *, {normalized_key("k")} AS key FROM docs)
        SELECT type, key, revision, timestamp, {rewritten} AS doc
        FROM keyed
        WHERE {wanted(upto)}"""


def main(upto: str, data: str, target: str, reference: str | None, max_lines: int, compare_only: bool) -> int:
    con = connect(next((path for path in (data, target, reference or "") if path.startswith("s3://")), data))
    limit_resources(con)
    fails = False
    with JobMetrics("monthly-data-dumps-duckdb") as metrics:
        metrics.summary(date=upto)
        if not compare_only:
            started = time.monotonic()
            options, null = DIALECTS["cdump"]
            spill = os.environ.get("OL_DUCKDB_TEMP_DIRECTORY")
            if spill:
                Path(spill).mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=spill) as work:
                parts = Path(work, "parts")
                parts.mkdir()
                chunk_files: Iterable[str | None]
                if is_parquet(data):
                    # One file is one chunk (about 3M rows), so the memory DuckDB needs does not grow with the table, a failure
                    # names its file, and the files already done are not made again
                    files = parquet_files(con, data)
                    files = files[:1] if max_lines else files
                    saved = f"{target}.parts-parquet" if target.startswith("s3://") else None
                    done = finished_chunks(saved) if saved else set()
                    chunk_files = [None if number in done else file for number, file in enumerate(files)]
                else:
                    chunk_rows = int(os.environ.get("OL_DUCKDB_CHUNK_ROWS", "3000000"))
                    if data.startswith("s3://"):
                        # Streaming it from the bucket takes hours at the pace DuckDB reads, and the connection is cut at about 17 minutes
                        command, env = rclone_command("copyto", remote(data), str(Path(work, "data.txt.gz")))
                        subprocess.run(command, env=env, check=True)
                        data = str(Path(work, "data.txt.gz"))
                    # An s3:// target keeps each chunk's output under <target>.parts-<chunk rows> as it goes, so a run that fails is picked up again from
                    # its last chunk; chunks of another size are other rows
                    saved = f"{target}.parts-{chunk_rows}" if target.startswith("s3://") else None
                    done = finished_chunks(saved) if saved else set()
                    chunk_files = (str(chunk) if chunk else None for chunk in read_chunks(data, chunk_rows, Path(work), max_lines, skip=done))

                # Each thread writes a gzip file of its own, which is several times faster than one gzip stream; gzip files joined end to end read as one
                def write_chunk(cursor: duckdb.DuckDBPyConnection, number: int, chunk: str) -> None:
                    query = cdump_query(chunk, upto, max_lines) if is_parquet(chunk) else cdump_query(chunk, upto)
                    cursor.sql(query).write_csv(f"{parts}/{number:06d}", **options, na_rep=null, compression="gzip", per_thread_output=True)
                    if saved:
                        save_chunk(sorted(parts.glob(f"{number:06d}/*")), number, saved)
                        shutil.rmtree(parts / f"{number:06d}")

                chunks = 0
                if is_parquet(data):
                    # One file keeps only a few of DuckDB's threads busy, so several are made at once; each needs the same memory as one alone
                    todo = [(number, chunk) for number, chunk in enumerate(chunk_files) if chunk is not None]
                    chunks = len(files)
                    with ThreadPoolExecutor(int(os.environ.get("OL_DUCKDB_FILES_AT_ONCE", "3"))) as pool:
                        for future in [pool.submit(write_chunk, con.cursor(), number, chunk) for number, chunk in todo]:
                            future.result()
                else:
                    for number, chunk in enumerate(chunk_files):
                        chunks = number + 1
                        if chunk is not None:
                            write_chunk(con, number, chunk)
                if saved:
                    publish_saved(chunks, saved, target)
                else:
                    publish(sorted(parts.glob("*/*")), target)
            metrics.set("write_seconds", round(time.monotonic() - started, 1), table="cdump")
        if reference:
            started = time.monotonic()
            old_rows, new_rows, only_old, only_new, sample_old, sample_new = compare(con, "cdump", reference, target)
            metrics.set("compare_seconds", round(time.monotonic() - started, 1), table="cdump")
            metrics.set("rows", new_rows, table="cdump")
            verdict, fails = judge(old_rows, new_rows, only_old, only_new, float(os.environ.get("OL_DUCKDB_MAX_DIFF_RATIO", "0")))
            print(f"cdump: {new_rows} lines, oldump.py's {old_rows} lines: {verdict}")
            if only_old or only_new:
                metrics.set("differing_rows", max(only_old, only_new), table="cdump")
                print(f"  only in oldump.py's: {only_old}, first 5: {show(sample_old)}\n  only in duckdb's: {only_new}, first 5: {show(sample_new)}")
        metrics.set("failed_tables", int(fails))
    return int(fails)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("date", type=parse_date, help="the cdump keeps revisions made before the end of this day; empty means yesterday")
    parser.add_argument("data")
    parser.add_argument("target")
    parser.add_argument("reference", nargs="?", help="the cdump oldump.py wrote from the same data table dump, to compare with; without it nothing is compared")
    parser.add_argument("--max-lines", type=int, default=0, help="read only the first N lines of the data table dump (of Parquet files, of the first file)")
    parser.add_argument("--compare-only", action="store_true", help="compare the cdump already at <target> without writing it")
    args = parser.parse_args()
    if not args.target.startswith("s3://"):
        Path(args.target).parent.mkdir(parents=True, exist_ok=True)
    sys.exit(main(args.date.isoformat(), args.data, args.target, args.reference, args.max_lines, args.compare_only))
