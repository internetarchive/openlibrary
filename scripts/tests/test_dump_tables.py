import sys
from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock

# dump_tables imports _init_path (for its side effect), which only works from the scripts directory.
sys.modules["_init_path"] = MagicMock()

from scripts.dump_tables import parse_date, statement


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
