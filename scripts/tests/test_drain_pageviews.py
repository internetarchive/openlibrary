from datetime import UTC, date, datetime, timedelta

import duckdb
import fakeredis

from openlibrary.utils import pageviews
from openlibrary.utils.job_metrics import JobMetrics

from ..drain_pageviews import drain


def files(store):
    return sorted(str(p.relative_to(store)) for p in store.rglob("*") if p.is_file())


def test_drain(tmp_path):
    client = fakeredis.FakeRedis()
    start = datetime(2026, 12, 31, 22, 0, tzinfo=UTC)
    for minute in range(0, 3 * 60, 5):
        window = pageviews.window_key(start + timedelta(minutes=minute))
        client.hincrby(window, "work|OL1W|OL1W|OL2M|u|1|s", 2)
        client.hincrby(window, "home||||s|0|n", 1)
    now = datetime(2027, 1, 1, 1, 1, 30, tzinfo=UTC)  # 00:00-01:00 is finished, but not yet settled

    drain(str(tmp_path), client, now, JobMetrics("test"))

    assert files(tmp_path) == ["daily/2026-12-31.parquet", "hourly/2026-12-31/22.parquet", "hourly/2026-12-31/23.parquet", "monthly/2026-12.parquet"]
    assert duckdb.sql(f"SELECT * FROM '{tmp_path}/monthly/2026-12.parquet'").fetchall() == [
        (date(2026, 12, 31), "home", None, None, None, "spider", False, "none", "valkey", 24),
        (date(2026, 12, 31), "work", "OL1W", "OL1W", "OL2M", "user", True, "search", "valkey", 48),
    ]
    assert duckdb.sql(f"SELECT min(window_start), count(*) FROM '{tmp_path}/hourly/2026-12-31/23.parquet'").fetchall() == [(datetime(2026, 12, 31, 23, 0), 24)]

    # A later run adds what has finished since, and writes the others again only once deleted
    (tmp_path / "hourly/2026-12-31/22.parquet").unlink()
    (tmp_path / "monthly/2026-12.parquet").unlink()
    client.delete(pageviews.window_key(start))
    drain(str(tmp_path), client, now + timedelta(hours=1), JobMetrics("test"))

    assert files(tmp_path) == [
        "daily/2026-12-31.parquet",
        "hourly/2026-12-31/22.parquet",
        "hourly/2026-12-31/23.parquet",
        "hourly/2027-01-01/00.parquet",
        "monthly/2026-12.parquet",
    ]
    assert duckdb.sql(f"SELECT sum(views) FROM '{tmp_path}/hourly/2026-12-31/22.parquet'").fetchall() == [(33,)]
    assert duckdb.sql(f"SELECT sum(views) FROM '{tmp_path}/daily/2026-12-31.parquet'").fetchall() == [(72,)]


def test_drain_leaves_old_days_to_the_backfill(tmp_path):
    # A day the backfill is writing: hourly files and no day file yet
    (tmp_path / "hourly/2026-12-01").mkdir(parents=True)
    duckdb.sql("SELECT TIMESTAMP '2026-12-01 10:00' AS window_start, 1::BIGINT AS views").write_parquet(str(tmp_path / "hourly/2026-12-01/10.parquet"))

    drain(str(tmp_path), fakeredis.FakeRedis(), datetime(2026, 12, 20, tzinfo=UTC), JobMetrics("test"))

    assert files(tmp_path) == ["hourly/2026-12-01/10.parquet"]
