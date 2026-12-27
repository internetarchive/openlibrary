#!/usr/bin/env python3
"""Write the page views counted in Valkey (openlibrary/utils/pageviews.py) to Parquet files in the page view store.

Each run writes the files that are missing from the store:

* ``hourly/YYYY-MM-DD/HH.parquet``: each finished hour still in Valkey, one row per 5-minute window and field.
* ``daily/YYYY-MM-DD.parquet``: each finished day, summed from its hourly files.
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

# pageviews.py percent-encodes keys, so "|" only separates a field's parts
_HOUR_ROWS = """
    SELECT
        window_start, f[1] AS page_type, nullif(f[2], '') AS page_key, nullif(f[3], '') AS work_key, nullif(f[4], '') AS edition_key,
        CASE f[5] WHEN 'u' THEN 'user' WHEN 'a' THEN 'automated' ELSE 'spider' END AS agent_type,
        f[6] = '1' AS logged_in,
        CASE f[7] WHEN 'n' THEN 'none' WHEN 'i' THEN 'internal' WHEN 's' THEN 'search' WHEN 'e' THEN 'external' ELSE 'unknown' END AS referer,
        views
    FROM (SELECT unnest(?)::TIMESTAMP AS window_start, string_split(unnest(?), '|') AS f, unnest(?)::BIGINT AS views)
    ORDER BY page_type, page_key, window_start
"""
_DAY_ROWS = """
    SELECT window_start::DATE AS date, * EXCLUDE (window_start, views), sum(views)::BIGINT AS views
    FROM read_parquet(?) GROUP BY ALL ORDER BY page_type, page_key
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
        write(con.sql(_HOUR_ROWS, params=[windows, fields, views]), target)
    return sum(views)


def connect(store: str) -> duckdb.DuckDBPyConnection:
    """A DuckDB connection that can read and write the store."""
    con = duckdb.connect()
    if store.startswith("s3://"):
        endpoint = urlsplit(os.environ["AWS_ENDPOINT_URL"])
        con.execute(
            "CREATE SECRET (TYPE s3, KEY_ID ?, SECRET ?, ENDPOINT ?, USE_SSL ?, URL_STYLE 'path')",
            [os.environ["AWS_ACCESS_KEY_ID"], os.environ["AWS_SECRET_ACCESS_KEY"], endpoint.netloc, endpoint.scheme == "https"],
        )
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

    last_day = f"{now - SETTLE - timedelta(days=1):%Y-%m-%d}"
    daily = {Path(path).stem for path in files if path.startswith("daily/")}
    days = sorted(day for day in {Path(path).parent.name for path in files if path.startswith("hourly/")} - daily if day <= last_day)
    for day in days:
        write(con.sql(_DAY_ROWS, params=[f"{store}/hourly/{day}/*.parquet"]), f"{store}/daily/{day}.parquet")
        metrics.inc("files", kind="daily")
    monthly = {Path(path).stem for path in files if path.startswith("monthly/")}
    for month in {day[:7] for day in days} | ({day[:7] for day in daily} - monthly):
        write(con.sql("FROM read_parquet(?) ORDER BY page_type, page_key, date", params=[f"{store}/daily/{month}-*.parquet"]), f"{store}/monthly/{month}.parquet")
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
