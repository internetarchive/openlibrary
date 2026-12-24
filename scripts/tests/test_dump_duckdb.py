import gzip
import sys
from unittest.mock import MagicMock

import pytest

# The script imports _init_path (for its side effect), which only works from the scripts directory.
sys.modules["_init_path"] = MagicMock()

from scripts.dump_duckdb import BUCKETS, MAX_SHARDS, MIN_SHARDS, input_bytes, main, name, shard_count
from scripts.tests.test_dump_tables_duckdb import fake_s3  # noqa: F401 a fixture


def lines(path):
    return gzip.decompress(path.read_bytes()).decode().splitlines()


def test_shard_count_follows_the_size_of_the_cdump_within_limits():
    assert shard_count(0) == MIN_SHARDS
    assert shard_count(53_000_000_000) == 67
    assert shard_count(10**15) == MAX_SHARDS


def test_input_bytes_of_a_local_file(tmp_path):
    (tmp_path / "x").write_bytes(b"12345")
    assert input_bytes(str(tmp_path / "x")) == 5


def test_input_bytes_of_a_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        input_bytes(str(tmp_path / "missing"))


def test_input_bytes_of_an_s3_object(fake_s3):  # noqa: F811
    (fake_s3 / "bucket").mkdir()
    (fake_s3 / "bucket/cdump.gz").write_bytes(b"x" * 1234)
    assert input_bytes("s3://bucket/cdump.gz") == 1234


def test_input_bytes_raises_when_rclone_cannot_say(fake_s3):  # noqa: F811
    with pytest.raises(RuntimeError, match="could not read the size"):
        input_bytes("s3://bucket/missing.gz")


def test_names():
    assert name(None, "2026-12-21") == "ol_dump_2026-12-21.txt.gz"
    assert [name(bucket, "2026-12-21") for bucket in BUCKETS] == [
        "ol_dump_editions_2026-12-21.txt.gz",
        "ol_dump_authors_2026-12-21.txt.gz",
        "ol_dump_works_2026-12-21.txt.gz",
        "ol_dump_redirects_2026-12-21.txt.gz",
        "ol_dump_deletes_2026-12-21.txt.gz",
        "ol_dump_lists_2026-12-21.txt.gz",
        "ol_dump_other_2026-12-21.txt.gz",
    ]


@pytest.fixture
def cdump(tmp_path):
    rows = [
        ("/type/work", "/works/OL1W", 1, "2026-01-01T00:00:00", '{"v": 1}'),
        ("/type/work", "/works/OL1W", 3, "2026-03-01T00:00:00", '{"v": 3}'),
        ("/type/work", "/works/OL1W", 2, "2026-02-01T00:00:00", '{"v": 2}'),
        ("/type/edition", "/books/OL2M", 1, "2026-01-01T00:00:00", "{}"),
        ("/type/language", "/languages/en", 1, "2026-01-01T00:00:00", "{}"),
        ("/type/author", "/authors/OL3A", 1, "2026-01-01T00:00:00", "{}"),
        ("/type/redirect", "/works/OL4W", 1, "2026-01-01T00:00:00", "{}"),
        ("/type/delete", "/works/OL5W", 1, "2026-01-01T00:00:00", "{}"),
        ("/type/list", "/people/a/lists/OL6L", 1, "2026-01-01T00:00:00", "{}"),
    ]
    path = tmp_path / "cdump.txt.gz"
    path.write_bytes(gzip.compress("".join("\t".join(map(str, row)) + "\n" for row in rows).encode()))
    return path


def test_keeps_the_latest_revision_and_splits_by_type(cdump, tmp_path):
    store = tmp_path / "store"
    assert main("2026-12-21", str(cdump), str(store), None, False) == 0

    work = '/type/work\t/works/OL1W\t3\t2026-03-01T00:00:00\t{"v": 3}'
    assert sorted(lines(store / "ol_dump_2026-12-21.txt.gz")) == sorted(
        [
            work,
            "/type/edition\t/books/OL2M\t1\t2026-01-01T00:00:00\t{}",
            "/type/language\t/languages/en\t1\t2026-01-01T00:00:00\t{}",
            "/type/author\t/authors/OL3A\t1\t2026-01-01T00:00:00\t{}",
            "/type/redirect\t/works/OL4W\t1\t2026-01-01T00:00:00\t{}",
            "/type/delete\t/works/OL5W\t1\t2026-01-01T00:00:00\t{}",
            "/type/list\t/people/a/lists/OL6L\t1\t2026-01-01T00:00:00\t{}",
        ]
    )
    assert lines(store / "ol_dump_works_2026-12-21.txt.gz") == [work]
    assert lines(store / "ol_dump_other_2026-12-21.txt.gz") == ["/type/language\t/languages/en\t1\t2026-01-01T00:00:00\t{}"]
    assert lines(store / "ol_dump_authors_2026-12-21.txt.gz") == ["/type/author\t/authors/OL3A\t1\t2026-01-01T00:00:00\t{}"]
    assert not (store / "ol_dump.parts").exists()


def test_keeps_each_keys_latest_revision_across_shards(tmp_path, monkeypatch):
    monkeypatch.setenv("OL_DUCKDB_SHARDS", "5")
    rows = [("/type/work", f"/works/OL{n}W", revision, "2026-01-01T00:00:00", f'{{"n": {n}, "r": {revision}}}') for n in range(300) for revision in (2, 1, 3)]
    path = tmp_path / "cdump.txt.gz"
    path.write_bytes(gzip.compress("".join("\t".join(map(str, row)) + "\n" for row in rows).encode()))
    store = tmp_path / "store"
    assert main("2026-12-21", str(path), str(store), None, False) == 0
    assert sorted(lines(store / "ol_dump_works_2026-12-21.txt.gz")) == sorted(
        f'/type/work\t/works/OL{n}W\t3\t2026-01-01T00:00:00\t{{"n": {n}, "r": 3}}' for n in range(300)
    )


def test_compares_with_the_reference(cdump, tmp_path):
    reference = tmp_path / "reference"
    store = tmp_path / "store"
    main("2026-12-21", str(cdump), str(reference), None, False)
    assert main("2026-12-21", str(cdump), str(store), str(reference), False) == 0
    (reference / name("works", "2026-12-21")).write_bytes(gzip.compress(b""))
    assert main("2026-12-21", str(cdump), str(store), str(reference), True) == 1


def test_a_type_without_documents_still_gets_an_empty_file(tmp_path):
    path = tmp_path / "cdump.txt.gz"
    path.write_bytes(gzip.compress(b"/type/work\t/works/OL1W\t1\t2026-01-01T00:00:00\t{}\n"))
    store = tmp_path / "store"
    assert main("2026-12-21", str(path), str(store), None, False) == 0
    assert lines(store / "ol_dump_editions_2026-12-21.txt.gz") == []
    assert len(lines(store / "ol_dump_works_2026-12-21.txt.gz")) == 1
