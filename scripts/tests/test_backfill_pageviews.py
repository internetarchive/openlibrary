import gzip
import json
import logging
from datetime import date, datetime, timedelta
from unittest.mock import Mock

import duckdb
import httpx2
import pytest

from openlibrary.utils.job_metrics import JobMetrics

from .. import backfill_pageviews
from ..backfill_pageviews import archive_logs, backfill_day, main, open_log, page

BROWSER = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
BOT = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
DAY = date(2026, 12, 31)
START = datetime(2026, 12, 31)
NOW = datetime(2027, 1, 10)


def line(time: datetime, target: str, ip="0.1.2.3", status=200, referer="-", user_agent=BROWSER, protocol="HTTP/2.0", method="GET") -> str:
    return f'{ip} openlibrary.org - [{time:%d/%b/%Y:%H:%M:%S} +0000] "{method} {target} {protocol}" {status} 1234 "{referer}" "{user_agent}" 0.050\n'


def time_of(log_line: str) -> datetime:
    return datetime.strptime(log_line.split("[")[1][:20], "%d/%b/%Y:%H:%M:%S")


def day_lines(*lines: str) -> list[str]:
    """``lines`` in time order, between lines from before and after the day, so the logs cover all of it."""
    return [line(START - timedelta(minutes=30), "/"), *sorted(lines, key=time_of), line(START + timedelta(days=1, minutes=10), "/")]


def write_logs(tmp_path, lines: list[str]) -> list[str]:
    """``lines`` as two gzipped logs, split at 06:45 as logrotate splits them."""
    rotate_at = START + timedelta(hours=6, minutes=45)
    logs = []
    for name, part in (("before", [x for x in lines if time_of(x) < rotate_at]), ("after", [x for x in lines if time_of(x) >= rotate_at])):
        with gzip.open(log := tmp_path / f"{name}.log.gz", "wt") as f:
            f.writelines(part)
        logs.append(str(log))
    return logs


def files(store) -> list[str]:
    return sorted(str(p.relative_to(store)) for p in store.rglob("*.parquet"))


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("/search/authors?q=tolkien", ("search", "authors", "", "")),
        ("/people/someone/lists/OL4L/Favourites", ("list", "OL4L", "", "")),
        ("/works/OL1W/The_Hobbit/edit", ("other", "/works/OL{work_id}W/{title}/edit", "", "")),
        ("/works/OL1W/The_Hobbit?m=history", ("other", "/works/OL{work_id}W/{title}?m=history", "", "")),
        ("/people/someone/books/want-to-read", ("other", "/people/{username}/books/want-to-read", "", "")),
        ("/verify_human", None),
        ("/ia_auth?redirect=/", None),
        ("/partials?_component=CarouselLoadMore", None),
    ],
)
def test_page(target, expected):
    assert page(target) == expected


def test_backfill_day(tmp_path):
    at = START + timedelta(hours=10)
    crawler = START - timedelta(minutes=2)
    lines = day_lines(
        # Before the day, so not counted
        line(START - timedelta(minutes=1), "/works/OL1W/The_Hobbit", ip="0.5.5.5"),
        # The same visitor in one window counts once, with their first request's referer
        line(at, "/works/OL1W/The_Hobbit", referer="https://www.google.com/"),
        line(at + timedelta(minutes=1), "/works/OL1W/The_Hobbit", referer="https://openlibrary.org/"),
        line(at + timedelta(minutes=5), "/works/OL1W/The_Hobbit"),
        # Spiders count by request, without keys
        line(at, "/books/OL2M/The_Hobbit", user_agent=BOT),
        line(at, "/books/OL2M/The_Hobbit", user_agent=BOT),
        # Not page views
        line(at, "/works/OL1W.json"),
        line(at, "/works/OL1W/The_Hobbit", status=404),
        line(at, "/works/OL1W/The_Hobbit", method="POST"),
        line(at, "/verify_human"),
        line(at + timedelta(hours=1, minutes=2), "/authors/OL3A/Tolkien", ip="0.6.6.6"),
        line(at + timedelta(hours=1, minutes=10), "/authors/OL3A/Tolkien", ip="0.6.6.6"),
        # A crawler scored just before the day: the trap marks it on its third scored request, the day's first
        *[line(crawler + timedelta(seconds=i), f"/subjects/s{i}?mode=all", ip="0.7.7.7") for i in range(2)],
        line(START + timedelta(seconds=1), "/subjects/s2?mode=all", ip="0.7.7.7"),
    )
    # nginx logs a request when it ends: one logged within GRACE of the end of its hour is counted, a later one isn't
    on_time = line(at + timedelta(minutes=59), "/works/OL1W/The_Hobbit", ip="0.6.6.6")
    too_late = line(at + timedelta(minutes=58), "/works/OL1W/The_Hobbit", ip="0.8.8.8")
    lines.insert(next(i for i, x in enumerate(lines) if time_of(x) == at + timedelta(hours=1, minutes=2)) + 1, on_time)
    lines.insert(next(i for i, x in enumerate(lines) if time_of(x) == at + timedelta(hours=1, minutes=10)) + 1, too_late)
    store = tmp_path / "store"
    metrics = JobMetrics("test")

    backfill_day(duckdb.connect(), str(store), DAY, write_logs(tmp_path, lines), NOW, metrics)

    assert files(store) == ["daily/2026-12-31.parquet", "hourly/2026-12-31/00.parquet", "hourly/2026-12-31/10.parquet", "hourly/2026-12-31/11.parquet"]
    assert duckdb.sql(f"FROM '{store}/hourly/2026-12-31/10.parquet' ORDER BY ALL").fetchall() == [
        (at, "edition", None, None, None, "spider", None, "none", "logs", 2),
        (at, "work", "OL1W", "OL1W", None, "user", None, "search", "logs", 1),
        (at + timedelta(minutes=5), "work", "OL1W", "OL1W", None, "user", None, "none", "logs", 1),
        (at + timedelta(minutes=55), "work", "OL1W", "OL1W", None, "user", None, "none", "logs", 1),
    ]
    assert duckdb.sql(f"SELECT page_key, agent_type, views FROM '{store}/hourly/2026-12-31/00.parquet'").fetchall() == [("s2", "automated", 1)]
    assert duckdb.sql(f"SELECT page_type, sum(views) FROM '{store}/daily/2026-12-31.parquet' GROUP BY ALL ORDER BY ALL").fetchall() == [
        ("author", 2),
        ("edition", 2),
        ("subject", 1),
        ("work", 3),
    ]
    assert 'ol_job_count_total{cronjob="test",name="late_views"} 1' in metrics.render()


def test_backfill_day_keeps_the_drains_hours(tmp_path):
    store = tmp_path / "store"
    (store / "hourly/2026-12-31").mkdir(parents=True)
    # A file the drain wrote before it had the source column
    duckdb.sql(
        "SELECT TIMESTAMP '2026-12-31 10:00' AS window_start, 'work' AS page_type, 'OL9W' AS page_key, 'OL9W' AS work_key, NULL::VARCHAR AS edition_key,"
        " 'user' AS agent_type, false AS logged_in, 'none' AS referer, 7::BIGINT AS views"
    ).write_parquet(str(store / "hourly/2026-12-31/10.parquet"))
    lines = day_lines(line(START + timedelta(hours=10), "/works/OL1W/The_Hobbit"), line(START + timedelta(hours=11), "/works/OL1W/The_Hobbit"))

    backfill_day(duckdb.connect(), str(store), DAY, write_logs(tmp_path, lines), NOW, JobMetrics("test"))

    assert duckdb.sql(f"SELECT page_key, views FROM '{store}/hourly/2026-12-31/10.parquet'").fetchall() == [("OL9W", 7)]
    assert duckdb.sql(f"SELECT page_key, logged_in, source, views FROM '{store}/daily/2026-12-31.parquet' ORDER BY ALL").fetchall() == [
        ("OL1W", None, "logs", 1),
        ("OL9W", False, None, 7),
    ]


def test_backfill_day_needs_logs_of_the_whole_day(tmp_path):
    store = tmp_path / "store"
    lines = [line(START + timedelta(hours=1), "/"), line(START + timedelta(days=1, minutes=10), "/")]
    with pytest.raises(RuntimeError, match="not all of 2026-12-31"):
        backfill_day(duckdb.connect(), str(store), DAY, write_logs(tmp_path, lines), NOW, JobMetrics("test"))
    assert files(store) == []


def test_backfill_day_writes_a_day_with_a_gap(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger=backfill_pageviews.logger.name)
    store = tmp_path / "store"
    lines = day_lines(line(START + timedelta(hours=6), "/"), line(START + timedelta(hours=23), "/"))
    backfill_day(duckdb.connect(), str(store), DAY, write_logs(tmp_path, lines), NOW, JobMetrics("test"))
    assert files(store) == ["daily/2026-12-31.parquet", "hourly/2026-12-31/06.parquet", "hourly/2026-12-31/23.parquet"]
    assert "The longest stretch of 2026-12-31 with no lines: 17:00:00" in caplog.text


def test_backfill_day_skips_a_done_day(tmp_path):
    store = tmp_path / "store"
    (store / "daily").mkdir(parents=True)
    duckdb.sql("SELECT 1 AS views").write_parquet(str(store / "daily/2026-12-31.parquet"))
    # Reading this would fail
    backfill_day(duckdb.connect(), str(store), DAY, [str(tmp_path / "missing.log.gz")], NOW, JobMetrics("test"))


def test_backfill_day_leaves_the_last_week_to_the_drain(tmp_path):
    with pytest.raises(ValueError, match="in the last week"):
        backfill_day(duckdb.connect(), str(tmp_path), DAY, [], datetime(2027, 1, 2), JobMetrics("test"))


def test_months(tmp_path):
    store = tmp_path / "store"
    logs = write_logs(tmp_path, day_lines(line(START + timedelta(hours=10), "/")))
    backfill_day(duckdb.connect(), str(store), DAY, logs, NOW, JobMetrics("test"))
    main(str(store), [DAY], None, None, True, JobMetrics("test"))
    assert duckdb.sql(f"SELECT date, sum(views) FROM '{store}/monthly/2026-12.parquet' GROUP BY ALL").fetchall() == [(DAY, 1)]

    # The month is still written when a day failed, and then the step fails
    with pytest.raises(RuntimeError, match="1 days have no day file: 2026-12-30"):
        main(str(store), [date(2026, 12, 30), DAY], None, None, True, JobMetrics("test"))
    assert (store / "monthly/2026-12.parquet").exists()


def test_list_file(tmp_path, monkeypatch):
    monkeypatch.setattr(backfill_pageviews, "archive_logs", lambda day: ["log"] if day == DAY else [])
    main(str(tmp_path), [date(2026, 12, 30), DAY], None, str(tmp_path / "out/days"), False, JobMetrics("test"))
    assert json.loads((tmp_path / "out/days").read_text()) == ["2026-12-31"]


def test_archive_logs(monkeypatch):
    names = {
        "ia_webserverlogs_20261213": ["openlibrary/20261213-ol-www1-access.log.gz", "openlibrary/20261213-ol-covers1-access.log.gz"],
        "ia_webserverlogs_20261214": ["openlibrary/20261214-ol-www1-access.log.gz"],
        "ia_webserverlogs_20261207": ["openlibrary/20261207-ol-www1-access.log.gz"],
        # A missed rotation: one log of December 8 to 12, named for its last day
        "ia_webserverlogs_20261211": ["openlibrary/20261211-ol-www1-access.log.gz"],
    }

    def get(self, url, **kwargs):
        item = url.split("/")[-2]
        return Mock(json=lambda: {"result": [{"name": name} for name in names.get(item, [])]})

    monkeypatch.setattr(backfill_pageviews.httpx2.Client, "get", get)
    url = "https://archive.org/download/ia_webserverlogs_{0}/openlibrary/{0}-ol-www1-access.log.gz"
    assert archive_logs(date(2026, 12, 14)) == [url.format(20261213), url.format(20261214)]
    assert archive_logs(date(2026, 12, 10)) == [url.format(20261211)]
    assert archive_logs(date(2026, 12, 8)) == [url.format(20261207), url.format(20261211)]
    assert archive_logs(date(2026, 1, 1)) == []


@pytest.mark.parametrize("location", ["https://example.com/log.gz", "http://ia800.us.archive.org/log.gz"])
def test_open_log_keeps_the_keys_on_archive_org(monkeypatch, location):
    monkeypatch.setenv("IA_ACCESS_KEY_ID", "key")
    monkeypatch.setenv("IA_SECRET_ACCESS_KEY", "secret")
    urls = []

    def handler(request):
        urls.append(str(request.url))
        assert request.headers["Authorization"] == "LOW key:secret"
        return httpx2.Response(302, headers={"location": location})

    real_client = backfill_pageviews.httpx2.Client
    monkeypatch.setattr(backfill_pageviews.httpx2, "Client", lambda **kwargs: real_client(transport=httpx2.MockTransport(handler), **kwargs))
    with pytest.raises(ValueError, match="Not following"):
        open_log("https://archive.org/download/item/log.gz")
    assert urls == ["https://archive.org/download/item/log.gz"]


class _Chunks(httpx2.SyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks

    def __iter__(self):
        return iter(self.chunks)


def test_open_log_streams_gzip_redirect_and_closes(monkeypatch):
    monkeypatch.setenv("IA_ACCESS_KEY_ID", "key")
    monkeypatch.setenv("IA_SECRET_ACCESS_KEY", "secret")
    lines = [line(START + timedelta(seconds=i), f"/books/OL{i}M") for i in range(500)]
    compressed = gzip.compress("".join(lines).encode("latin-1"))
    seen: list[httpx2.Request] = []
    responses: list[httpx2.Response] = []
    chunks_yielded: list[int] = []

    class TrackedStream(httpx2.SyncByteStream):
        def __iter__(self):
            for i in range(0, len(compressed), 1024):
                chunk = compressed[i : i + 1024]
                chunks_yielded.append(len(chunk))
                yield chunk

    def handler(request):
        seen.append(request)
        assert request.headers["Authorization"] == "LOW key:secret"
        if len(seen) == 1:
            response = httpx2.Response(302, headers={"location": "https://ia800.us.archive.org/download/item/log.gz"})
        else:
            response = httpx2.Response(200, stream=TrackedStream())
        responses.append(response)
        return response

    real_client = backfill_pageviews.httpx2.Client
    monkeypatch.setattr(
        backfill_pageviews.httpx2,
        "Client",
        lambda **kwargs: real_client(transport=httpx2.MockTransport(handler), **kwargs),
    )
    with open_log("https://archive.org/download/item/log.gz") as f:
        assert list(f) == lines
    assert [str(r.url) for r in seen] == ["https://archive.org/download/item/log.gz", "https://ia800.us.archive.org/download/item/log.gz"]
    assert len(chunks_yielded) > 1
    assert all(r.is_closed for r in responses)


def test_open_log_http_error_closes_response(monkeypatch):
    monkeypatch.setenv("IA_ACCESS_KEY_ID", "key")
    monkeypatch.setenv("IA_SECRET_ACCESS_KEY", "secret")
    responses: list[httpx2.Response] = []

    def handler(request):
        response = httpx2.Response(404, stream=_Chunks([b"not found"]))
        responses.append(response)
        return response

    real_client = backfill_pageviews.httpx2.Client
    monkeypatch.setattr(backfill_pageviews.httpx2, "Client", lambda **kwargs: real_client(transport=httpx2.MockTransport(handler), **kwargs))
    with pytest.raises(httpx2.HTTPStatusError):
        open_log("https://archive.org/download/item/log.gz")
    assert responses[0].is_closed


def test_open_log_too_many_redirects(monkeypatch):
    monkeypatch.setenv("IA_ACCESS_KEY_ID", "key")
    monkeypatch.setenv("IA_SECRET_ACCESS_KEY", "secret")
    responses: list[httpx2.Response] = []

    def handler(request):
        response = httpx2.Response(302, headers={"location": "https://ia800.us.archive.org/download/item/log.gz"})
        responses.append(response)
        return response

    real_client = backfill_pageviews.httpx2.Client
    monkeypatch.setattr(backfill_pageviews.httpx2, "Client", lambda **kwargs: real_client(transport=httpx2.MockTransport(handler), **kwargs))
    with pytest.raises(RuntimeError, match="Too many redirects"):
        open_log("https://archive.org/download/item/log.gz")
    assert len(responses) == 5
    assert all(r.is_closed for r in responses)


def test_open_log_timeout_propagates(monkeypatch):
    monkeypatch.setenv("IA_ACCESS_KEY_ID", "key")
    monkeypatch.setenv("IA_SECRET_ACCESS_KEY", "secret")
    real_client = backfill_pageviews.httpx2.Client
    monkeypatch.setattr(
        backfill_pageviews.httpx2,
        "Client",
        lambda **kwargs: real_client(transport=httpx2.MockTransport(lambda r: (_ for _ in ()).throw(httpx2.ReadTimeout("slow"))), **kwargs),
    )
    with pytest.raises(httpx2.ReadTimeout):
        open_log("https://archive.org/download/item/log.gz")
