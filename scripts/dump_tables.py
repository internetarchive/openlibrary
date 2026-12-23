#!/usr/bin/env python
"""Writes tables of the monthly data dump, each as a gzipped file in the dump's format.

    dump_tables.py <yyyy-mm-dd or empty for yesterday> <out dir> [--limit N] [table ...]

Runs scripts/dump-<table>.sql and streams its COPY output into <out dir>/ol_dump_<table>_<date>.txt.gz. No table
means all the small ones. `data`, the Infobase table that oldump.py reads, is large, so it is only dumped when
named, into <out dir>/data.txt.gz; --limit N dumps only N of its rows, to test the stages after it. Settings come
from OL_* env vars like the other jobs'; covers-metadata is read from the coverstore database on the same server.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import gzip
import json
import os
import subprocess
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import _init_path  # noqa: F401 Imported for its side effect of setting PYTHONPATH
import psycopg

from openlibrary.settings import get_settings, load_settings
from openlibrary.utils.job_metrics import JobMetrics

SCRIPTS = Path(__file__).parent
# table -> (database, file name). The name is the dump's, so it keeps its underscore.
TABLES = {
    "reading-log": ("openlibrary", "ol_dump_reading-log_{date}.txt.gz"),
    "ratings": ("openlibrary", "ol_dump_ratings_{date}.txt.gz"),
    "covers-metadata": ("coverstore", "ol_dump_covers_metadata_{date}.txt.gz"),
    "wikidata": ("openlibrary", "ol_dump_wikidata_{date}.txt.gz"),
    "data": ("openlibrary", "data.txt.gz"),
}
SMALL_TABLES = [table for table in TABLES if table != "data"]


def statement(table: str, upto: date, limit: int = 0) -> str:
    sql = (SCRIPTS / f"dump-{table}.sql").read_text()
    return sql.replace(":'upto'", f"'{upto.isoformat()}'").replace(":limit", str(limit) if limit else "ALL")


def connection_args(database: str) -> dict:
    s = get_settings()
    password = s.infobase__db_parameters__password
    return {
        "host": s.infobase__db_parameters__host,
        "port": s.infobase__db_parameters__port,
        "user": s.infobase__db_parameters__username.get_secret_value() if s.infobase__db_parameters__username else None,
        "password": password.get_secret_value() if password else None,
        "dbname": s.infobase__db_parameters__database if database == "openlibrary" else database,
    }


def rclone_command(*args: str) -> tuple[list[str], dict]:
    """Returns the command and environment to run rclone with, on the dumps bucket's S3 endpoint."""
    env = {
        **os.environ,
        "RCLONE_S3_PROVIDER": "Ceph",
        "RCLONE_S3_ENV_AUTH": "true",
        "RCLONE_S3_ENDPOINT": os.environ["AWS_ENDPOINT_URL"],
        "RCLONE_S3_NO_CHECK_BUCKET": "true",
        "RCLONE_S3_CHUNK_SIZE": "64M",
        "RCLONE_CONFIG": "",
    }
    return [os.environ.get("RCLONE", "rclone"), *args], env


def remote(url: str) -> str:
    """Returns rclone's name for an s3:// URL."""
    parts = urlsplit(url)
    return f":s3:{parts.netloc}{parts.path}"


class S3GzipWriter:
    """Gzips what is written into an s3:// object through rclone, and counts the rows and compressed bytes.

    The table can be bigger than the pod's disk, so nothing is written locally. A stream that is aborted leaves no object behind.
    gzip runs as its own process so that compressing doesn't take the time this process needs to read the rows.
    """

    def __init__(self, target: str) -> None:
        self.target = target
        self.rows = 0
        self.size = 0
        command, env = rclone_command("rcat", remote(target))
        self.rcat = subprocess.Popen(command, stdin=subprocess.PIPE, env=env)
        # -n leaves out the name and time, which keeps the same rows byte-identical between runs
        self.gzip = subprocess.Popen(["gzip", "-n"], stdin=subprocess.PIPE, stdout=self.rcat.stdin)
        assert self.rcat.stdin
        self.rcat.stdin.close()

    def add(self, chunk) -> None:
        assert self.gzip.stdin
        self.rows += bytes(chunk).count(b"\n")
        self.gzip.stdin.write(chunk)

    def finish(self) -> None:
        assert self.gzip.stdin
        self.gzip.stdin.close()
        if self.gzip.wait():
            raise RuntimeError(f"gzip for {self.target} exited {self.gzip.returncode}")
        if self.rcat.wait():
            raise RuntimeError(f"rclone rcat {self.target} exited {self.rcat.returncode}")
        command, env = rclone_command("size", "--json", remote(self.target))
        # The object is already uploaded, so a size that can't be read only leaves the bytes metric at 0 and must not abort
        listing = subprocess.run(command, env=env, check=False, capture_output=True)
        with contextlib.suppress(ValueError, KeyError, TypeError):
            self.size = json.loads(listing.stdout)["bytes"]

    def abort(self) -> None:
        self.gzip.kill()
        self.rcat.kill()
        self.gzip.wait()
        self.rcat.wait()
        assert self.gzip.stdin
        with contextlib.suppress(OSError):
            self.gzip.stdin.close()
        command, env = rclone_command("deletefile", remote(self.target))
        subprocess.run(command, env=env, check=False)


class LocalGzipWriter:
    """Gzips what is added into a local file, written under another name until it is finished."""

    def __init__(self, target: str) -> None:
        self.target = Path(target)
        self.partial = self.target.with_name(self.target.name + ".tmp")
        self.rows = 0
        self.size = 0
        self.raw = self.partial.open("wb")
        # mtime=0 keeps the same rows byte-identical between runs
        self.gzip = gzip.GzipFile(fileobj=self.raw, mode="wb", mtime=0)

    def add(self, chunk) -> None:
        self.rows += bytes(chunk).count(b"\n")
        self.gzip.write(chunk)

    def finish(self) -> None:
        self.gzip.close()
        self.raw.close()
        self.partial.rename(self.target)
        self.size = self.target.stat().st_size

    def abort(self) -> None:
        self.gzip.close()
        self.raw.close()
        self.partial.unlink(missing_ok=True)


class CopyProgress:
    """Reports how many rows a long copy has written, at most every `interval` seconds, to the log, the metrics and Argo.

    `expected` is an estimate of the total rows, 0 when unknown; the progress shown stops at it.
    """

    def __init__(self, table: str, expected: int, metrics: JobMetrics, interval: float = 60) -> None:
        self.table = table
        self.expected = expected
        self.metrics = metrics
        self.interval = interval
        self.started = self.last = time.monotonic()

    def update(self, rows: int) -> None:
        now = time.monotonic()
        if now - self.last < self.interval:
            return
        self.last = now
        rate = rows / (now - self.started)
        of = f" of about {self.expected}" if self.expected else ""
        print(f"{self.table}: {rows} rows{of}, {rate:.0f} rows/s", flush=True)
        self.metrics.set("rows_written", rows, table=self.table)
        if self.expected:
            self.metrics.progress(min(rows, self.expected), self.expected)


async def estimated_rows(conn: psycopg.AsyncConnection, table: str, limit: int) -> int:
    """Returns how many rows the copy of `table` will write, as far as Postgres's statistics know; 0 if unknown."""
    if limit:
        return limit
    if table != "data":
        return 0
    cursor = await conn.execute("SELECT reltuples::bigint FROM pg_class WHERE oid = 'data'::regclass")
    row = await cursor.fetchone()
    return max(row[0], 0) if row else 0


async def dump_table(table: str, upto: date, limit: int, out_dir: str, metrics: JobMetrics) -> None:
    database, name = TABLES[table]
    target = f"{out_dir}/{name.format(date=upto.isoformat())}"
    started = time.monotonic()
    writer = S3GzipWriter(target) if target.startswith("s3://") else LocalGzipWriter(target)
    try:
        async with await psycopg.AsyncConnection.connect(**connection_args(database)) as conn:
            progress = CopyProgress(table, await estimated_rows(conn, table, limit), metrics)
            async with conn.cursor().copy(statement(table, upto, limit).encode()) as copy:
                async for chunk in copy:
                    writer.add(chunk)
                    progress.update(writer.rows)
        writer.finish()
    except BaseException:
        writer.abort()
        raise
    metrics.inc("rows", writer.rows, table=table)
    metrics.inc("bytes", writer.size, table=table)
    metrics.set("seconds", round(time.monotonic() - started, 1), table=table)


def parse_date(value: str) -> date:
    return date.fromisoformat(value) if value else datetime.now(UTC).date() - timedelta(days=1)


def main(tables: list[str], upto: date, limit: int, out_dir: str) -> None:
    load_settings(None)
    if not out_dir.startswith("s3://"):
        Path(out_dir).mkdir(parents=True, exist_ok=True)
    with JobMetrics("monthly-data-dumps") as metrics:
        metrics.summary(date=upto.isoformat())
        for i, table in enumerate(tables):
            asyncio.run(dump_table(table, upto, limit, out_dir, metrics))
            metrics.progress(i + 1, len(tables))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("date", type=parse_date, help="dump rows created up to and including this day; empty means yesterday")
    parser.add_argument("out_dir", help="a directory, or an s3:// prefix, which rclone streams to")
    parser.add_argument("--limit", type=int, default=0, help="rows of `data` to dump; 0 means all")
    parser.add_argument("tables", nargs="*", choices=list(TABLES), help="default: all but data")
    args = parser.parse_args()
    main(args.tables or SMALL_TABLES, args.date, args.limit, args.out_dir.rstrip("/"))
