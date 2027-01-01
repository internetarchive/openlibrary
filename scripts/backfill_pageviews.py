#!/usr/bin/env python3
"""Backfill the page view store (scripts/drain_pageviews.py) from Open Library's nginx access logs.

Each UTC day is counted from its logs and written as the drain writes it: the hourly files the store lacks, and the day's
file, summed from all of its hours. A day with a day file and no hourly files is done (the bucket deletes hourly files
after 30 days), and is skipped. The last week is refused: the drain writes those days, and sums them into day files.

``--months`` writes the monthly files of the days' months, then fails if any of the days has no day file. The days leave
the monthly files alone, because days run side by side would write over each other's.

The logs are the ``openlibrary/YYYYMMDD-ol-www*-access.log.gz`` files of archive.org's ``ia_webserverlogs_YYYYMMDD``
items, read with the S3 keys in ``IA_ACCESS_KEY_ID`` and ``IA_SECRET_ACCESS_KEY``, or the ``--logs`` files. They are in
nginx's ``iacombined`` format. Views are counted as openlibrary/utils/pageviews.py counts them, with its functions,
except that the logs don't say:

* whether the visitor was logged in, so ``logged_in`` is NULL;
* the response's content type, so whether a request is a page goes by its URL;
* the ``Sec-Fetch-*`` and ``Purpose`` headers, so prefetches and pages fetched by scripts count.
"""

from __future__ import annotations

import argparse
import gzip
import io
import json
import logging
import os
import re
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import IO, TYPE_CHECKING
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

import httpx2

from openlibrary.utils import pageviews, prometheus
from openlibrary.utils.job_metrics import JobMetrics
from scripts.drain_pageviews import _HOUR_ROWS, HOUR, RECENT, connect, write, write_daily, write_monthly

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    import duckdb

logger = logging.getLogger("openlibrary.pageviews.backfill")

DAY = timedelta(days=1)
# nginx logs a request when it ends, so a slow one comes after later ones; an hour is written once the logs are this far past it
GRACE = timedelta(minutes=5)
# Each archived log runs from one log rotation (about 06:45 UTC) to the next, and is named for the day before the rotation
# that ended it. A missed rotation makes a log of several days, named for its last.
_ARCHIVE_LOG = re.compile(r"openlibrary/(\d{8})-ol-www\d+-access\.log\.gz")
LOOKAHEAD = 7

# $ip_hashed $http_host $remote_user [$time_local] "$request" $status $body_bytes_sent "$http_referer" "$http_user_agent" ...
_LINE = re.compile(r'(\S+) (\S+) \S+ \[([^\]]+)\] "(\S+) (\S+) ([^"]*)" (\d{3}) \S+ "([^"]*)" "([^"]*)"')
_NOT_PAGE = re.compile(
    r"^/(static|images|cdn|api)/|^/qrcode|\.(json|rss|atom|xml|txt|opds|js|css|ico|png|jpe?g|gif|svg|webp|woff2?|map|pdf|epub|csv|ya?ml)(\?|$)", re.IGNORECASE
)
# Requests the pages make in the background (old sign-in checks, fragments loaded by JavaScript), which the logs can't tell from pages
_NOT_SHOWN = ("/ia_auth", "/partials")
# nginx's crawler trap (olsystem's etc/nginx/tagger.js, with docker/web_nginx.conf's maps) adds up each IP's scores, and sends
# the app X-HHCL: 1 for an IP whose score reaches TRAP_THRESHOLD; a score lasts until TRAP_TTL after the IP's last scored request
_TRAP_8 = re.compile(r"[?&]show_page_status=[^&]")
_TRAP_3 = re.compile(r"^/(qrcode|admin|wp-login|show-records)|/edit(/|$|\?)|(v|m|action|redirect)=|mode=all", re.IGNORECASE)
_TRAP_1 = re.compile(r"^/subjects/|^/authors/OL|^/search\?", re.IGNORECASE)
TRAP_THRESHOLD = 8
TRAP_TTL = timedelta(minutes=5)
WINDOW = timedelta(minutes=pageviews.WINDOW_MINUTES)

# A record page's path: the record's key, the readable title the web.py app takes out, and the rest
_RECORD = re.compile(r"^(/(?:works/OL\d+W|books/OL\d+M|authors/OL\d+A)|(?:/people/[^/]+)?/(?:lists|series)/OL\d+L)(/[^/]+)?(/.*)?$")
_KEY_TEMPLATES = [
    (re.compile(r"^/people/[^/]+"), "/people/{username}"),
    (re.compile(r"/(lists|series)/OL\d+L"), r"/\1/{list_id}"),
    (re.compile(r"OL\d+W"), "OL{work_id}W"),
    (re.compile(r"OL\d+M"), "OL{edition_id}M"),
    (re.compile(r"OL\d+A"), "OL{author_id}A"),
]

agent = lru_cache(maxsize=2**16)(pageviews.agent)


@lru_cache(maxsize=2**18)
def _route(path: str) -> str:
    """The route template openlibrary/utils/prometheus.py names a GET of ``path`` with."""
    if path in {"/", "/search"} or path.startswith("/search/"):
        return path
    if path.startswith("/subjects/"):
        return "/subjects/{key}"
    record = _RECORD.match(path)
    # Matching FastAPI's routes is slow, and none of them is a record page
    if (not record or record[3]) and (fastapi := prometheus.fastapi_route_name("GET", path)):
        return fastapi
    if record:
        key, title, rest = record.groups()
        for pattern, template in _KEY_TEMPLATES:
            key = pattern.sub(template, key)
        return key + ("/{title}" if title else "") + (rest or "")
    if path.startswith(("/people/", "/account/")):
        return _KEY_TEMPLATES[0][0].sub(_KEY_TEMPLATES[0][1], path)
    return prometheus.key_template(path)


def page(target: str) -> tuple[str, str, str, str] | None:
    """``(page_type, page_key, work_key, edition_key)``, or None for a target that isn't a page."""
    path, _, query = target.partition("?")
    path = unquote(path)
    if path == "/verify_human" or path.startswith(_NOT_SHOWN):
        return None
    mode = parse_qs(query).get("m", ["view"])[0]
    return pageviews.page(path, query, _route(path) if mode == "view" else f"{_route(path)}?m={mode}")


def views(lines: Iterable[str], start: datetime, end: datetime) -> Iterator[tuple[datetime, str]]:
    """The time and Valkey field of each page view from ``start`` to ``end`` in the log ``lines``, as pageviews.count counts it.
    Reading stops at the first line GRACE past ``end``; it fails if the lines don't cover all of start to end."""
    trap: dict[str, tuple[datetime, int]] = {}  # IP: its last scored request and its score
    seen: set[tuple[str, ...]] = set()
    window = datetime.min
    clock = ("", datetime.min)
    # The crawler trap's scores, and so whether a view is automated, depend on the IP's requests before start
    warm_up = start - TRAP_TTL
    # The first and last lines' times, and the longest stretch without a line from start to end
    first, last, gap = datetime.max, datetime.min, timedelta()
    for line in lines:
        # The time comes first, so that lines outside the day are skipped without being parsed
        if (bracket := line.find(" [")) < 0:
            continue
        if (at := line[bracket + 2 : bracket + 28]) != clock[0]:
            try:
                clock = (at, datetime.strptime(at, "%d/%b/%Y:%H:%M:%S %z").astimezone(UTC).replace(tzinfo=None))
            except ValueError:
                continue
        time = clock[1]
        if start <= time and last < end:
            gap = max(gap, time - max(last, start))
        first, last = min(first, time), max(last, time)
        if time < warm_up:
            continue
        if time >= end + GRACE:
            break
        if not (m := _LINE.match(line)):
            continue
        ip, host, _, method, target, protocol, status, referer, user_agent = m.groups()
        if time >= window + WINDOW:
            window = time.replace(minute=time.minute - time.minute % pageviews.WINDOW_MINUTES, second=0)
            seen.clear()
            trap = {ip: scored for ip, scored in trap.items() if time < scored[0] + TRAP_TTL}
        referer = None if referer in {"-", ""} else referer
        scored_at, score = trap.get(ip, (datetime.min, 0))
        if time >= scored_at + TRAP_TTL:
            score = 0
        if add := 8 if _TRAP_8.search(target) else 0 if referer else 3 if _TRAP_3.search(target) else 1 if _TRAP_1.search(target) else 0:
            score += add
            trap[ip] = (time, score)

        if not start <= time < end or method != "GET" or status != "200" or _NOT_PAGE.search(target) or not (parts := page(target)):
            continue
        user_agent = None if user_agent in {"-", ""} else user_agent
        agent_type = agent(user_agent, "1" if score >= TRAP_THRESHOLD else None, protocol)
        page_type, *keys = parts
        if agent_type == "s":
            keys = ["", "", ""]
        elif (visitor := (ip, user_agent or "", *parts)) in seen:
            continue
        else:
            seen.add(visitor)
        yield time, "|".join((page_type, *keys, agent_type, "", pageviews.referer(referer, host.split(":")[0].lower())))
    if first > start or last < end:
        raise RuntimeError(f"The logs run from {first} to {last}, not all of {start:%Y-%m-%d}")
    # Not an error, since outages leave real gaps; a long one can also mean a log is missing
    logger.info("The longest stretch of %s with no lines: %s", f"{start:%Y-%m-%d}", gap)


class _ResponseStream(io.RawIOBase):
    """Bounded-memory file-like view of a streaming httpx2 response."""

    def __init__(self, response: httpx2.Response):
        self._chunks = response.iter_bytes(chunk_size=64 * 1024)
        self._buffer = b""

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        while not self._buffer:
            try:
                self._buffer = next(self._chunks)
            except StopIteration:
                return 0
        n = min(len(b), len(self._buffer))
        b[:n] = self._buffer[:n]
        self._buffer = self._buffer[n:]
        return n


class _ResponseTextIO(io.TextIOWrapper):
    """Closes both the gzip stream and its owning httpx2 client/response (GzipFile does not close a supplied fileobj)."""

    def __init__(self, response: httpx2.Response, client: httpx2.Client):
        self._response = response
        self._client = client
        super().__init__(gzip.GzipFile(fileobj=_ResponseStream(response)), encoding="latin-1")

    def close(self) -> None:
        try:
            super().close()
        finally:
            self._response.close()
            self._client.close()


def archive_logs(day: date) -> list[str]:
    """The URLs of the archived logs that hold ``day``, in time order: the first log named on or after the day before,
    which holds the day's start, and the first named on or after the day, if that is another log. Empty if there are none."""
    named: dict[date, str] = {}
    with httpx2.Client(follow_redirects=True, max_redirects=30) as client:
        for offset in range(-1, LOOKAHEAD):
            item = f"ia_webserverlogs_{day + timedelta(days=offset):%Y%m%d}"
            response = client.get(f"https://archive.org/metadata/{item}/files", timeout=60)
            response.raise_for_status()
            for file in response.json().get("result", []):
                if m := _ARCHIVE_LOG.fullmatch(file["name"]):
                    named[datetime.strptime(m[1], "%Y%m%d").date()] = f"https://archive.org/download/{item}/{file['name']}"
            if any(name >= day for name in named):
                break
    first = min((name for name in named if name >= day - DAY), default=None)
    rest = min((name for name in named if name >= day), default=None)
    if first is None or rest is None:
        return []
    return [named[first]] if first == rest else [named[first], named[rest]]


def open_log(source: str) -> IO[str]:
    if not source.startswith("https://"):
        return gzip.open(source, "rt", encoding="latin-1")
    # The items are private, and archive.org redirects downloads to a datanode, so the keys go with each redirect, to archive.org only
    auth = {"Authorization": f"LOW {os.environ['IA_ACCESS_KEY_ID']}:{os.environ['IA_SECRET_ACCESS_KEY']}"}
    url = source
    for _ in range(5):
        parts = urlsplit(url)
        if parts.scheme != "https" or ((host := parts.hostname or "") != "archive.org" and not host.endswith(".archive.org")):
            raise ValueError(f"Not following a redirect off archive.org over HTTPS: {parts.scheme}://{parts.hostname}")
        client = httpx2.Client(follow_redirects=False)
        try:
            response = client.send(client.build_request("GET", url, headers=auth, timeout=60), stream=True)
        except Exception:
            client.close()
            raise
        if not response.has_redirect_location:
            try:
                response.raise_for_status()
                return _ResponseTextIO(response, client)
            except Exception:
                response.close()
                client.close()
                raise
        url = urljoin(url, response.headers["location"])
        response.close()
        client.close()
    raise RuntimeError(f"Too many redirects for {source}")


def read(sources: list[str]) -> Iterator[str]:
    for source in sources:
        logger.info("Reading %s", source)
        with open_log(source) as f:
            yield from f


def backfill_day(con: duckdb.DuckDBPyConnection, store: str, day: date, logs: list[str] | None, now: datetime, metrics: JobMetrics) -> None:
    """Writes the day's missing hourly files and its day file from ``logs``, or else from its archived logs."""
    start = datetime.combine(day, datetime.min.time())
    end = start + DAY
    if end > now - RECENT:
        raise ValueError(f"{day} is in the last week, which the drain writes")
    existing = {file for (file,) in con.execute("SELECT file FROM glob(?)", [f"{store}/hourly/{day}/*.parquet"]).fetchall()}
    # A pattern, since DuckDB's glob() returns an S3 path without one as it is, whether the file exists or not
    has_day_file = bool(con.execute("SELECT file FROM glob(?)", [f"{store}/daily/{day}*.parquet"]).fetchall())
    missing = [start + HOUR * i for i in range(24) if f"{store}/hourly/{start + HOUR * i:%Y-%m-%d/%H}.parquet" not in existing]
    if has_day_file and (not existing or not missing):
        logger.info("%s is done", day)
        metrics.inc("days", result="done")
        return
    sources = logs or archive_logs(day)
    if not sources:
        raise RuntimeError(f"No archived logs hold {day}")

    open_hours: dict[datetime, Counter[tuple[str, str]]] = {hour: Counter() for hour in missing}
    con.execute(f"CREATE OR REPLACE TEMP TABLE hours AS {_HOUR_ROWS} LIMIT 0", {"windows": [], "fields": [], "views": [], "source": "logs"})

    def flush(hour: datetime) -> None:
        counts = open_hours.pop(hour)
        if counts:
            windows, fields = zip(*counts, strict=True)
            con.execute(f"INSERT INTO hours {_HOUR_ROWS}", {"windows": list(windows), "fields": list(fields), "views": list(counts.values()), "source": "logs"})
        metrics.inc("views", counts.total())
        metrics.progress(int((hour + HOUR - start) / timedelta(minutes=1)), 24 * 60)
        logger.info("%s: %d views", f"{hour:%Y-%m-%d %H}:00", counts.total())

    for time, field in views(read(sources), start, end):
        hour = time.replace(minute=0, second=0)
        if hour in open_hours:
            open_hours[hour][f"{time.replace(minute=time.minute - time.minute % pageviews.WINDOW_MINUTES):%Y-%m-%d %H:%M}", field] += 1
        elif hour in missing:
            metrics.inc("late_views")
        for done in [h for h in open_hours if h + HOUR + GRACE <= time]:
            flush(done)
    for hour in list(open_hours):
        flush(hour)

    hours = con.sql(
        "FROM hours" + (" UNION ALL BY NAME FROM read_parquet($existing, union_by_name = true)" if existing else ""),
        params={"existing": sorted(existing)} if existing else None,
    )
    write_daily(con, store, f"{day}", metrics, hours)
    for hour in missing:
        rows = con.sql(
            "FROM hours WHERE window_start >= $hour AND window_start < $hour + INTERVAL 1 HOUR ORDER BY page_type, page_key, window_start", params={"hour": hour}
        )
        if rows.limit(1).fetchall():
            write(rows, f"{store}/hourly/{hour:%Y-%m-%d/%H}.parquet")
            metrics.inc("files", kind="hourly")
    metrics.inc("days", result="written")


def main(store: str, days: list[date], logs: list[str] | None, list_file: str | None, months: bool, metrics: JobMetrics) -> None:
    if list_file:
        found = []
        for day in days:
            if logs or archive_logs(day):
                found.append(f"{day}")
            else:
                logger.warning("No archived logs hold %s", day)
        metrics.inc("days_listed", len(found))
        Path(list_file).parent.mkdir(parents=True, exist_ok=True)
        Path(list_file).write_text(json.dumps(found))
        return
    con = connect(store)
    if months:
        for month in sorted({f"{day:%Y-%m}" for day in days}):
            if con.execute("SELECT file FROM glob(?)", [f"{store}/daily/{month}-*.parquet"]).fetchall():
                write_monthly(con, store, month, metrics)
        done = {Path(file).stem for (file,) in con.execute("SELECT file FROM glob(?)", [f"{store}/daily/*.parquet"]).fetchall()}
        if undone := [f"{day}" for day in days if f"{day}" not in done]:
            raise RuntimeError(f"{len(undone)} days have no day file: {', '.join(undone)}")
        return
    for day in days:
        backfill_day(con, store, day, logs, datetime.now(UTC).replace(tzinfo=None), metrics)


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
    logger.setLevel(logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("store", help="the page view store, as for scripts/drain_pageviews.py")
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--start", type=date.fromisoformat, help="the first UTC day, yyyy-mm-dd")
    which.add_argument("--days", type=lambda value: [date.fromisoformat(day) for day in json.loads(value)], help="the days, as --list-file writes them")
    parser.add_argument("--end", type=lambda value: date.fromisoformat(value) if value else None, help="the last UTC day, yyyy-mm-dd; without it, only --start")
    parser.add_argument("--logs", nargs="+", help="read these gzipped nginx access logs, in time order, instead of archive.org's")
    parser.add_argument("--list-file", help="write the days that have archived logs to this file as a JSON list, and nothing else")
    parser.add_argument("--months", action="store_true", help="write the monthly files of the days' months, and nothing else")
    args = parser.parse_args()
    if args.end and (not args.start or args.end < args.start):
        parser.error("--end must come with --start, and not before it")
    with JobMetrics("pageviews-backfill") as metrics:
        # Steps that end before counting these still report them, so each Workflow step's series starts at 0
        for name in ("days_listed", "views", "late_views"):
            metrics.inc(name, 0)
        for result in ("written", "done"):
            metrics.inc("days", 0, result=result)
        days = args.days or [args.start + timedelta(days=i) for i in range(((args.end or args.start) - args.start).days + 1)]
        main(args.store, days, args.logs, args.list_file, args.months, metrics)
