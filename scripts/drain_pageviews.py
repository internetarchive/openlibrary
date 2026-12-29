#!/usr/bin/env python3
"""Write the page views counted in Valkey (openlibrary/utils/pageviews.py) to Parquet files in the page view store.

Each run writes the files that are missing from the store:

* ``hourly/YYYY-MM-DD/HH.parquet``: each finished hour still in Valkey, one row per 5-minute window and field.
* ``daily/YYYY-MM-DD.parquet``: each finished day of the last week, summed from its hourly files.
* ``monthly/YYYY-MM.parquet``: every day of a month, sorted by page, so a lookup of one page reads little of it.
  Written again each time a day of the month is.

Valkey keeps each window for two days, so a run catches up on runs that didn't happen. To rebuild a file, delete it.
"""

from __future__ import annotations

import argparse
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

import duckdb
import redis

from openlibrary.settings import load_settings
from openlibrary.utils import pageviews
from openlibrary.utils.job_metrics import JobMetrics

HOUR = timedelta(hours=1)
# Views reach Valkey up to pageviews.FLUSH_SECS after their window ends
SETTLE = timedelta(minutes=2)
# Hours that started longer ago than this may have lost windows to the TTL
MAX_AGE = timedelta(seconds=pageviews.TTL_SECS) - HOUR
# The drain sums only days this recent into day and month files; older days are scripts/backfill_pageviews.py's, which writes its own
RECENT = timedelta(days=7)

# pageviews.py percent-encodes keys, so "|" only separates a field's parts. source is where the counts came from: valkey (this script)
# or logs (scripts/backfill_pageviews.py, which leaves logged_in empty, for unknown); files written before it had the column lack it.
_HOUR_ROWS = """
    SELECT
        window_start, f[1] AS page_type, nullif(f[2], '') AS page_key, nullif(f[3], '') AS work_key, nullif(f[4], '') AS edition_key,
        CASE f[5] WHEN 'u' THEN 'user' WHEN 'a' THEN 'automated' ELSE 'spider' END AS agent_type,
        CASE f[6] WHEN '1' THEN true WHEN '0' THEN false END AS logged_in,
        CASE f[7] WHEN 'n' THEN 'none' WHEN 'i' THEN 'internal' WHEN 's' THEN 'search' WHEN 'e' THEN 'external' ELSE 'unknown' END AS referer,
        $source::VARCHAR AS source, views
    FROM (SELECT unnest($windows)::TIMESTAMP AS window_start, string_split(unnest($fields), '|') AS f, unnest($views)::BIGINT AS views)
    ORDER BY page_type, page_key, window_start
"""
_DAY_ROWS = """
    SELECT window_start::DATE AS date, * EXCLUDE (window_start, views), sum(views)::BIGINT AS views
    FROM hours GROUP BY ALL ORDER BY page_type, page_key
"""


def write(rel: duckdb.DuckDBPyRelation, target: str) -> None:
    if not target.startswith("s3://"):
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    rel.write_parquet(target, compression="zstd")


def drain_hour(con: duckdb.DuckDBPyConnection, client: redis.Redis, hour: datetime, target: str) -> int:
    """Writes the hour's counts to ``target``, if it had any; returns how many views it had."""
    windows, fields, views = [], [], []
    for minute in range(0, 60, pageviews.WINDOW_MINUTES):
        window = hour + timedelta(minutes=minute)
        for field, n in client.hgetall(pageviews.window_key(window)).items():
            windows.append(f"{window:%Y-%m-%d %H:%M}")
            fields.append(cast(bytes, field).decode())
            views.append(int(n))
    if views:
        write(con.sql(_HOUR_ROWS, params={"windows": windows, "fields": fields, "views": views, "source": "valkey"}), target)
    return sum(views)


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
        # The rest is for what DuckDB's limit does not cover: the rest of the process, and any gzip or rclone it runs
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


def connect(store: str) -> duckdb.DuckDBPyConnection:
    """A DuckDB connection that can read and write the store, within the pod's memory."""
    con = duckdb.connect()
    if store.startswith("s3://"):
        endpoint = urlsplit(os.environ["AWS_ENDPOINT_URL"])
        con.execute(
            "CREATE SECRET (TYPE s3, KEY_ID ?, SECRET ?, ENDPOINT ?, USE_SSL ?, URL_STYLE 'path')",
            [os.environ["AWS_ACCESS_KEY_ID"], os.environ["AWS_SECRET_ACCESS_KEY"], endpoint.netloc, endpoint.scheme == "https"],
        )
    limit_resources(con)
    return con


def drain(store: str, client: redis.Redis, now: datetime, metrics: JobMetrics) -> None:
    con = connect(store)
    files = {file.removeprefix(store + "/") for (file,) in con.execute("SELECT file FROM glob(?)", [store + "/**/*.parquet"]).fetchall()}

    hour = (now - MAX_AGE).replace(minute=0, second=0, microsecond=0) + HOUR
    while hour + HOUR + SETTLE <= now:
        if (path := f"hourly/{hour:%Y-%m-%d/%H}.parquet") not in files and (views := drain_hour(con, client, hour, f"{store}/{path}")):
            files.add(path)
            metrics.inc("files", kind="hourly")
            metrics.inc("views", views)
        hour += HOUR

    first_day, last_day = f"{now - SETTLE - RECENT:%Y-%m-%d}", f"{now - SETTLE - timedelta(days=1):%Y-%m-%d}"
    daily = {Path(path).stem for path in files if path.startswith("daily/") and Path(path).stem >= first_day}
    hourly = {Path(path).parent.name for path in files if path.startswith("hourly/")}
    days = sorted(day for day in hourly - daily if first_day <= day <= last_day)
    for day in days:
        write_daily(con, store, day, metrics)
    monthly = {Path(path).stem for path in files if path.startswith("monthly/")}
    for month in {day[:7] for day in days} | ({day[:7] for day in daily} - monthly):
        write_monthly(con, store, month, metrics)


def write_daily(con: duckdb.DuckDBPyConnection, store: str, day: str, metrics: JobMetrics, hours: duckdb.DuckDBPyRelation | None = None) -> None:
    """Writes the day's file, summed from ``hours``, its hourly rows, or else from its hourly files."""
    if hours is None:
        hours = con.read_parquet(f"{store}/hourly/{day}/*.parquet", union_by_name=True)
    write(cast(duckdb.DuckDBPyRelation, hours.query("hours", _DAY_ROWS)), f"{store}/daily/{day}.parquet")
    metrics.inc("files", kind="daily")


def write_monthly(con: duckdb.DuckDBPyConnection, store: str, month: str, metrics: JobMetrics) -> None:
    rows = con.sql("FROM read_parquet(?, union_by_name = true) ORDER BY page_type, page_key, date", params=[f"{store}/daily/{month}-*.parquet"])
    write(rows, f"{store}/monthly/{month}.parquet")
    metrics.inc("files", kind="monthly")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "store", help="a folder, or an s3://bucket URI (no trailing slash) with credentials in AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY and AWS_ENDPOINT_URL"
    )
    store = parser.parse_args().store
    client = redis.Redis.from_url(load_settings(None).async_cache_url)
    with JobMetrics("pageviews-drain") as metrics:
        drain(store, client, datetime.now(UTC), metrics)
