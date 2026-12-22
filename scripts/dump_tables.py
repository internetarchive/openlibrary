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
import gzip
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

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


async def dump_table(table: str, upto: date, limit: int, out_dir: Path, metrics: JobMetrics) -> None:
    database, name = TABLES[table]
    target = out_dir / name.format(date=upto.isoformat())
    partial = target.with_name(target.name + ".tmp")
    rows = 0
    started = time.monotonic()
    async with await psycopg.AsyncConnection.connect(**connection_args(database)) as conn, conn.cursor().copy(statement(table, upto, limit)) as copy:
        # mtime=0 keeps the same rows byte-identical between runs
        with partial.open("wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as out:
            async for chunk in copy:
                out.write(chunk)
                rows += bytes(chunk).count(b"\n")
    partial.rename(target)
    metrics.inc("rows", rows, table=table)
    metrics.inc("bytes", target.stat().st_size, table=table)
    metrics.set("seconds", round(time.monotonic() - started, 1), table=table)


def parse_date(value: str) -> date:
    return date.fromisoformat(value) if value else datetime.now(UTC).date() - timedelta(days=1)


def main(tables: list[str], upto: date, limit: int, out_dir: Path) -> None:
    load_settings(None)
    out_dir.mkdir(parents=True, exist_ok=True)
    with JobMetrics("monthly-data-dumps") as metrics:
        metrics.summary(date=upto.isoformat())
        for i, table in enumerate(tables):
            asyncio.run(dump_table(table, upto, limit, out_dir, metrics))
            metrics.progress(i + 1, len(tables))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("date", type=parse_date, help="dump rows created up to and including this day; empty means yesterday")
    parser.add_argument("out_dir", type=Path)
    parser.add_argument("--limit", type=int, default=0, help="rows of `data` to dump; 0 means all")
    parser.add_argument("tables", nargs="*", choices=list(TABLES), help="default: all but data")
    args = parser.parse_args()
    main(args.tables or SMALL_TABLES, args.date, args.limit, args.out_dir)
