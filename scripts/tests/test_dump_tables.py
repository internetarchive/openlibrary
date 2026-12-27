import sys
from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock

# dump_tables imports _init_path (for its side effect), which only works from the scripts directory.
sys.modules["_init_path"] = MagicMock()

from scripts.dump_tables import CopyProgress, parse_date, statement


def test_upto_is_filled_in():
    sql = statement("ratings", date(2026, 12, 21))
    assert "'2026-12-21'::date" in sql
    assert ":'upto'" not in sql


def test_table_without_upto_is_unchanged():
    assert "COPY wikidata" in statement("wikidata", date(2026, 12, 21))


def test_empty_date_is_yesterday():
    assert parse_date("") == datetime.now(UTC).date() - timedelta(days=1)
    assert parse_date("2026-12-21") == date(2026, 12, 21)


def test_limit_is_filled_in():
    assert "LIMIT ALL" in statement("data", date(2026, 12, 21))
    assert "LIMIT 1000" in statement("data", date(2026, 12, 21), 1000)


def test_copy_progress_reports_once_per_interval(monkeypatch, capsys):
    clock = iter([0.0, 30.0, 61.0, 125.0])
    monkeypatch.setattr("scripts.dump_tables.time.monotonic", lambda: next(clock))
    metrics = MagicMock()
    progress = CopyProgress("data", 1000, metrics, interval=60)
    progress.update(100)
    progress.update(300)
    progress.update(2000)
    assert metrics.set.call_args_list == [(("rows_written", 300), {"table": "data"}), (("rows_written", 2000), {"table": "data"})]
    assert metrics.progress.call_args_list == [((300, 1000),), ((1000, 1000),)]
    assert "data: 300 rows of about 1000" in capsys.readouterr().out


def test_copy_progress_without_an_estimate_leaves_argo_alone(monkeypatch):
    clock = iter([0.0, 61.0])
    monkeypatch.setattr("scripts.dump_tables.time.monotonic", lambda: next(clock))
    metrics = MagicMock()
    CopyProgress("ratings", 0, metrics).update(5)
    metrics.progress.assert_not_called()
