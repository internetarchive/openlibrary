import gzip
import sys
from datetime import date
from unittest.mock import MagicMock

import duckdb
import pytest

# The script imports _init_path (for its side effect), which only works from the scripts directory.
sys.modules["_init_path"] = MagicMock()

from scripts.dump_tables_duckdb import compare, limit_resources, write

UPTO = date(2026, 12, 21)


@pytest.fixture
def con():
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS pg")
    con.execute("CREATE SCHEMA pg.public")
    return con


def text(path):
    return gzip.decompress(path.read_bytes()).decode()


def test_ratings(con, tmp_path):
    con.execute("CREATE TABLE pg.public.ratings (work_id INT, rating INT, edition_id INT, created TIMESTAMP)")
    con.execute(
        """INSERT INTO pg.public.ratings VALUES
        (1, 5, 10, '2026-12-21 23:59:59'),
        (2, NULL, NULL, '2026-12-22 00:00:00'),
        (3, 4, 7, '2026-12-22 00:00:01')"""
    )
    write(con, "ratings", "pg", UPTO, str(tmp_path / "out.txt.gz"))
    assert text(tmp_path / "out.txt.gz").splitlines() == ["/works/OL1W\t/books/OL10M\t5\t2026-12-21", "/works/OL2W\t\\N\t\\N\t2026-12-22"]


def test_wikidata_csv_quotes_what_postgres_quotes(con, tmp_path):
    con.execute("CREATE TABLE pg.public.wikidata (id VARCHAR, data VARCHAR, updated TIMESTAMP)")
    con.execute("""INSERT INTO pg.public.wikidata VALUES ('Q1', '{"a": "x\ny"}', NULL), ('Q,2', '', '2025-05-05 05:05:05.5')""")
    write(con, "wikidata", "pg", UPTO, str(tmp_path / "out.txt.gz"))
    assert text(tmp_path / "out.txt.gz") == 'Q1\t"{""a"": ""x\ny""}"\t\nQ,2\t""\t2025-05-05 05:05:05.5\n'


def file(tmp_path, name, rows):
    path = tmp_path / name
    path.write_bytes(gzip.compress("".join(f"{row}\n" for row in rows).encode()))
    return str(path)


def test_compare_ignores_row_order_and_shows_differences(con, tmp_path):
    reference = file(tmp_path, "a.txt.gz", ["1\t2\t3\t2026-01-01", "4\t5\t6\t2026-01-02", "4\t5\t6\t2026-01-02"])
    same = file(tmp_path, "same.txt.gz", ["4\t5\t6\t2026-01-02", "1\t2\t3\t2026-01-01", "4\t5\t6\t2026-01-02"])
    other = file(tmp_path, "other.txt.gz", ["1\t2\t3\t2026-01-01", "4\t5\t6\t2026-01-02", "9\t9\t9\t2026-01-09"])
    assert compare(con, "covers-metadata", reference, same) == (3, 3, [], [])
    assert compare(con, "covers-metadata", reference, other) == (3, 3, [("4", "5", "6", "2026-01-02")], [("9", "9", "9", "2026-01-09")])


def test_compare_tells_an_empty_string_from_null(con, tmp_path):
    empty_string = file(tmp_path, "a.txt.gz", ['Q1\t""\t'])
    null = file(tmp_path, "b.txt.gz", ["Q1\t\t"])
    assert compare(con, "wikidata", empty_string, null) == (1, 1, [("Q1", "", None)], [("Q1", None, None)])


def test_limit_resources(con, monkeypatch, tmp_path):
    monkeypatch.setenv("OL_DUCKDB_MEMORY_LIMIT", "1GB")
    monkeypatch.setenv("OL_DUCKDB_TEMP_DIRECTORY", str(tmp_path / "spill"))
    monkeypatch.setenv("OL_DUCKDB_THREADS", "2")
    limit_resources(con)
    settings = dict(con.execute("SELECT name, value FROM duckdb_settings() WHERE name IN ('memory_limit', 'threads', 'temp_directory')").fetchall())
    assert settings["memory_limit"].startswith("953.6")
    assert settings["threads"] == "2"
    assert settings["temp_directory"] == str(tmp_path / "spill")
