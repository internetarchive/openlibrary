#!/usr/bin/env python
"""Dumps the small tables of the monthly data dump with DuckDB and compares them with dump_tables.py's files.

    dump_tables_duckdb.py <yyyy-mm-dd or empty for yesterday> <store> <reference store> [table ...]

DuckDB reads the tables from Postgres and writes <store>/ol_dump_<table>_<date>.txt.gz, in the dump's format.
<store> and <reference store> are directories or s3:// prefixes; the reference holds the files dump_tables.py wrote
for the same date. A table whose rows differ from its reference file, or that fails, fails the run. Settings come
from OL_* env vars. DuckDB's resources come from OL_DUCKDB_MEMORY_LIMIT (e.g. 10GB; unset, it is 70% of the pod's memory limit),
OL_DUCKDB_TEMP_DIRECTORY (where it spills past that limit), OL_DUCKDB_MAX_TEMP_SIZE and OL_DUCKDB_THREADS; any other left unset keeps
DuckDB's default.
OL_DUCKDB_CHUNK_ROWS (default 3000000) is how many lines of a big input DuckDB reads at a time.
OL_DUCKDB_MAX_DIFF_RATIO (default 0) is the share of a table's rows that may differ from the reference before the table
fails: the tables keep changing between the two reads.
"""

import argparse
import gzip
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Container, Iterator
from datetime import date
from itertools import islice
from pathlib import Path
from typing import Any

import _init_path  # noqa: F401 Imported for its side effect of setting PYTHONPATH
import duckdb

from openlibrary.settings import load_settings
from openlibrary.utils.job_metrics import JobMetrics
from scripts.drain_pageviews import connect
from scripts.dump_tables import SMALL_TABLES, TABLES, connection_args, parse_date, rclone_command, remote

# How Postgres's COPY writes each table, and what it writes for NULL. Its text format has no quoting;
# its csv format quotes only what it must.
TEXT = ({"sep": "\t", "quotechar": "", "escapechar": "", "header": False}, "\\N")
CSV = ({"sep": "\t", "header": False}, "")
DIALECTS: dict[str, tuple[dict[str, Any], str]] = {"cdump": TEXT, "reading-log": TEXT, "ratings": TEXT, "covers-metadata": TEXT, "wikidata": CSV}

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
    """Writes the table as one gzip file."""
    options, null = DIALECTS[table]
    write_rows(con.sql(QUERIES[table].format(db=db, upto=upto.isoformat())), target, options, null)


def write_rows(rows: duckdb.DuckDBPyRelation, target: str, options: dict, null: str) -> None:
    """Writes the rows as one gzip file, to a local path or an s3:// target.

    DuckDB compresses a single gzip stream on one core. Each thread writing a gzip file of its own is several times faster,
    and gzip files joined end to end read as one file. The threads' files go under OL_DUCKDB_TEMP_DIRECTORY.
    """
    spill = os.environ.get("OL_DUCKDB_TEMP_DIRECTORY")
    if spill:
        Path(spill).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=spill) as parts:
        rows.write_csv(f"{parts}/rows", **options, na_rep=null, compression="gzip", per_thread_output=True)
        publish(sorted(Path(parts, "rows").iterdir()), target)


def read_chunks(source: str, rows: int, directory: Path, max_lines: int = 0, skip: Container[int] = ()) -> Iterator[Path | None]:
    """Yields files of `rows` lines each from a gzip file, local or s3://, one at a time; each is deleted before the next is made.

    A chunk whose number is in `skip` is read past without being written, and yields None.

    Read in one go, DuckDB runs ahead of its query and holds what it has read, so a file of hundreds of GB needs
    memory to match. A chunk keeps that to its own size. `max_lines` stops after that many lines in all.
    """
    fetch = None
    if source.startswith("s3://"):
        command, env = rclone_command("cat", remote(source))
        fetch = subprocess.Popen(command, stdout=subprocess.PIPE, env=env)
        assert fetch.stdout
        compressed = fetch.stdout
    else:
        compressed = open(source, "rb")  # noqa: SIM115 closed below
    gunzip = subprocess.Popen(["gzip", "-dc"], stdin=compressed, stdout=subprocess.PIPE)
    compressed.close()
    assert gunzip.stdout
    chunk = directory / "chunk.tsv"
    taken = 0
    number = 0

    try:
        while not max_lines or taken < max_lines:
            wanted = min(rows, max_lines - taken) if max_lines else rows
            count = 0
            skipped = number in skip
            if skipped:
                count = sum(1 for _ in islice(gunzip.stdout, wanted))
            else:
                with chunk.open("wb") as out:
                    for line in islice(gunzip.stdout, wanted):
                        out.write(line)
                        count += 1
            if count < wanted:
                # A dropped stream also ends the input, with a cut-off last line; fail before anything reads it
                if gunzip.wait():
                    raise duckdb.Error(f"gzip -dc of {source} exited {gunzip.returncode}")
                if fetch and fetch.wait():
                    raise duckdb.Error(f"rclone cat {source} exited {fetch.returncode}")
            if not count:
                break
            taken += count
            number += 1
            yield None if skipped else chunk
    finally:
        for process in (gunzip, fetch):
            if process and process.poll() is None:
                process.kill()
                process.wait()
        chunk.unlink(missing_ok=True)


def publish(files: list[Path], target: str) -> None:
    """Writes the files, joined end to end, to a local path or an s3:// target."""
    if target.startswith("s3://"):
        upload(files, target)
        return
    with open(target, "wb") as out:
        for file in files:
            with file.open("rb") as part:
                shutil.copyfileobj(part, out)


def finished_chunks(prefix: str) -> set[int]:
    """Returns the numbers of the chunks `save_chunk` has stored under an s3:// prefix."""
    command, env = rclone_command("lsf", "--recursive", "--files-only", remote(prefix))
    listing = subprocess.run(command, env=env, check=False, capture_output=True, text=True)
    return {int(name[:-5]) for name in listing.stdout.split() if re.fullmatch(r"\d{6}\.done", name)}


def save_chunk(files: list[Path], number: int, prefix: str) -> None:
    """Stores a chunk's files under an s3:// prefix, then the marker `finished_chunks` looks for, so a half-stored chunk doesn't count."""
    command, env = rclone_command("purge", remote(f"{prefix}/{number:06d}"))
    subprocess.run(command, env=env, check=False)  # what an earlier, interrupted attempt at this chunk left
    for file in files:
        upload([file], f"{prefix}/{number:06d}/{file.name}")
    upload([], f"{prefix}/{number:06d}.done")


def publish_saved(chunks: int, prefix: str, target: str) -> None:
    """Joins the files of the chunks stored under an s3:// prefix, in order, into the s3:// target, then deletes them."""
    command, env = rclone_command("lsf", "--recursive", "--files-only", remote(prefix))
    listing = subprocess.run(command, env=env, check=True, capture_output=True, text=True).stdout.split()
    if missing := set(range(chunks)) - {int(name[:6]) for name in listing if name.endswith(".done")}:
        raise duckdb.Error(f"chunks {sorted(missing)[:5]} are not stored under {prefix}")
    names = sorted(name for name in listing if not name.endswith(".done") and int(name[:6]) < chunks)
    command, env = rclone_command("rcat", remote(target))
    with subprocess.Popen(command, stdin=subprocess.PIPE, env=env) as rcat:
        assert rcat.stdin
        for name in names:
            cat, cat_env = rclone_command("cat", remote(f"{prefix}/{name}"))
            subprocess.run(cat, env=cat_env, stdout=rcat.stdin, check=True)
        rcat.stdin.close()
    if rcat.returncode:
        raise duckdb.Error(f"rclone rcat {target} exited {rcat.returncode}")
    command, env = rclone_command("purge", remote(prefix))
    subprocess.run(command, env=env, check=False)


def upload(files: list[Path], target: str) -> None:
    """Streams the files, joined, to an s3:// target with rclone."""
    try:
        command, env = rclone_command("rcat", remote(target))
        with subprocess.Popen(command, stdin=subprocess.PIPE, env=env) as rclone:
            assert rclone.stdin
            try:
                for file in files:
                    with file.open("rb") as part:
                        shutil.copyfileobj(part, rclone.stdin)
                rclone.stdin.close()
            except BrokenPipeError:
                # rclone gave up early; its exit status below says why
                pass
    except (KeyError, OSError) as e:
        raise duckdb.Error(f"upload to {target} failed: {e!r}") from e
    if rclone.returncode:
        raise duckdb.Error(f"rclone rcat {target} exited {rclone.returncode}")


def write_empty_gzip(target: str) -> None:
    """Writes a gzip file with no lines to a local path or an s3:// URL."""
    empty = gzip.compress(b"", mtime=0)
    if target.startswith("s3://"):
        with tempfile.TemporaryDirectory(dir=os.environ.get("OL_DUCKDB_TEMP_DIRECTORY")) as directory:
            file = Path(directory, "empty.gz")
            file.write_bytes(empty)
            upload([file], target)
    else:
        Path(target).write_bytes(empty)


def compare(con: duckdb.DuckDBPyConnection, table: str, reference: str, target: str) -> tuple[int, int, int, int, list, list]:
    """Returns the rows of the reference and of the target, how many rows each has that the other lacks, and a few of those.

    Each file is read once, into a hash per row. A file is read again only to show rows that differ.
    """
    options, null = DIALECTS[table]
    rows = {}
    for name, path in (("old", reference), ("new", target)):
        # allow_quoted_nulls=false keeps "" (an empty string) apart from an empty field (NULL)
        con.register(f"{name}_source", con.read_csv(path, **options, na_values=null, all_varchar=True, allow_quoted_nulls=False, max_line_size=33554432))
        con.execute(f"CREATE OR REPLACE TEMP TABLE {name}_hashes AS SELECT hash(t) AS h FROM {name}_source t")
        rows[name] = con.execute(f"SELECT count(*) FROM {name}_hashes").fetchall()[0][0]
    missing = lambda a, b: f"SELECT h FROM {a}_hashes EXCEPT ALL SELECT h FROM {b}_hashes"  # noqa: E731
    only_old, only_new = (con.execute(f"SELECT count(*) FROM ({missing(a, b)})").fetchall()[0][0] for a, b in (("old", "new"), ("new", "old")))

    def sample(a: str, b: str) -> list:
        query = f"SELECT DISTINCT * EXCLUDE (h) FROM (SELECT *, hash(t) AS h FROM {a}_source t) WHERE h IN (SELECT h FROM ({missing(a, b)}) LIMIT 5)"
        return con.execute(query).fetchall()

    return rows["old"], rows["new"], only_old, only_new, sample("old", "new") if only_old else [], sample("new", "old") if only_new else []


def show(rows: list) -> str:
    """Formats sample rows for the log, with long values cut: a document can be megabytes."""
    return str([tuple(value[:200] + "…" if isinstance(value, str) and len(value) > 200 else value for value in row) for row in rows])


def judge(old_rows: int, new_rows: int, only_old: int, only_new: int, max_ratio: float) -> tuple[str, bool]:
    """Returns the verdict for a table, and whether it fails: more rows differ than the share of its rows that is allowed."""
    differing = max(only_old, only_new)
    if not differing:
        return "same", False
    if failed := differing > max_ratio * max(old_rows, new_rows):
        return f"{differing} rows differ: DIFFERENT", failed
    return f"{differing} rows differ, within the allowed share", failed


def pod_memory_limit(path: str = "/sys/fs/cgroup/memory.max") -> int | None:
    """Returns the memory limit of the pod in bytes, or None if there is none."""
    try:
        text = Path(path).read_text().strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None


def limit_resources(con: duckdb.DuckDBPyConnection) -> None:
    """DuckDB sizes itself to the machine, not to the pod, and does not count everything the process allocates."""
    if not os.environ.get("OL_DUCKDB_MEMORY_LIMIT") and (limit := pod_memory_limit()):
        # The rest is for what DuckDB's limit does not cover: the process's own memory, gzip and rclone
        con.execute("SET memory_limit = ?", [f"{int(limit * 0.7)}B"])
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
                old_rows, new_rows, only_old, only_new, sample_old, sample_new = compare(con, table, f"{reference}/{name}", f"{store}/{name}")
                metrics.set("compare_seconds", round(time.monotonic() - written, 1), table=table)
            except duckdb.Error as e:
                print(f"{table}: FAILED: {e}")
                failed.append(table)
                continue
            metrics.set("rows", new_rows, table=table)
            verdict, fails = judge(old_rows, new_rows, only_old, only_new, float(os.environ.get("OL_DUCKDB_MAX_DIFF_RATIO", "0")))
            print(f"{table}: {new_rows} rows, psql version {old_rows} rows: {verdict}")
            if only_old or only_new:
                metrics.set("differing_rows", max(only_old, only_new), table=table)
                print(f"  only in psql: {only_old}, first 5: {show(sample_old)}\n  only in duckdb: {only_new}, first 5: {show(sample_new)}")
            if fails:
                failed.append(table)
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
