import gzip
import sys
from unittest.mock import MagicMock

import duckdb
import pytest

# The script imports _init_path (for its side effect), which only works from the scripts directory.
sys.modules["_init_path"] = MagicMock()

import scripts.dump_duckdb as dump_module
from scripts.cdump_duckdb import cdump_query
from scripts.data_parquet import with_columns
from scripts.dump_duckdb import BUCKETS, MAX_SHARDS, MIN_SHARDS, input_bytes, main, name, shard_count
from scripts.tests.test_cdump_duckdb import doc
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


UPTO = "2026-06-15"


def parquet_data(tmp_path, rows, files=2):
    """Writes (thing_id, revision, document) rows as the Parquet files data_parquet.py --columns makes, in `files` files."""
    directory = tmp_path / "data"
    directory.mkdir()
    con = duckdb.connect()
    con.execute("CREATE TABLE data (thing_id BIGINT, revision BIGINT, data VARCHAR)")
    con.executemany("INSERT INTO data VALUES (?, ?, ?)", rows)
    for i in range(files):
        con.execute(f"COPY ({with_columns(f'SELECT * FROM data WHERE thing_id % {files} = {i}')}) TO '{directory}/part-{i:05d}.parquet' (FORMAT parquet)")
    return f"{directory}/"


DOCS = [
    (1, 1, doc("/works/OL1W", revision=1, modified="2026-01-01 00:00:00")),
    (1, 2, doc("/works/OL1W", revision=2, modified="2026-02-01 00:00:00")),
    (1, 3, doc("/works/OL1W", revision=3, modified="2026-03-01 00:00:00")),
    (1, 4, doc("/works/OL1W", revision=4, modified="2026-07-01 00:00:00")),  # after the cut
    (2, 1, doc("/b/OL2M", "/type/edition", revision=1)),
    (3, 5, doc("/books/OL2M", "/type/edition", revision=5)),  # the same key as thing 2 once it is renamed
    (4, 1, doc("/a/OL3A", "/type/author", revision=1, name="Ann")),
    (5, 1, doc("/admin/x", "/type/object")),
    (6, 1, doc("/people/ann", "/type/user")),
    (7, 2, doc("/people/ann/lists/OL4L", "/type/list", revision=2)),
    (8, 1, doc("/works/OL5W", "/type/redirect")),
    (9, 1, doc("/works/OL6W", "/type/delete")),
    (10, 1, doc("/languages/en", "/type/language")),
    (10, 1, doc("/languages/en", "/type/language")),  # read twice, which the old dump keeps twice
]


def test_the_dump_from_parquet_is_the_dump_from_the_cdump(tmp_path):
    data = parquet_data(tmp_path, DOCS)
    cdump = tmp_path / "cdump.txt.gz"
    duckdb.connect().sql(cdump_query(data, UPTO, 0)).write_csv(str(cdump), sep="\t", quotechar="", escapechar="", header=False, compression="gzip")
    old, new = tmp_path / "old", tmp_path / "new"
    assert main(UPTO, str(cdump), str(old), None, compare_only=False) == 0
    assert main(UPTO, data, str(new), None, compare_only=False) == 0
    assert sorted(path.name for path in new.iterdir()) == sorted(path.name for path in old.iterdir())
    for path in old.iterdir():
        assert sorted(lines(new / path.name)) == sorted(lines(path)), path.name
    assert len(lines(new / f"ol_dump_{UPTO}.txt.gz")) == 8


def test_a_dump_from_parquet_that_failed_resumes_after_its_last_saved_file(tmp_path, monkeypatch, fake_s3):  # noqa: F811
    monkeypatch.setenv("OL_DUCKDB_FILES_AT_ONCE", "1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "x")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "x")
    data = parquet_data(tmp_path, DOCS, files=3)
    store = "s3://bucket/runs/x"
    queried = []
    real = dump_module.cdump_query

    def flaky(path, upto, max_lines=0, only=None):
        queried.append(path)
        if len(queried) == 3:
            raise duckdb.Error("the pod went away")
        return real(path, upto, max_lines, only)

    monkeypatch.setattr(dump_module, "cdump_query", flaky)
    with pytest.raises(duckdb.Error, match="went away"):
        main(UPTO, data, store, None, compare_only=False)

    queried.clear()
    monkeypatch.setattr(dump_module, "cdump_query", lambda path, upto, max_lines=0, only=None: queried.append(path) or real(path, upto, max_lines, only))
    assert main(UPTO, data, store, None, compare_only=False) == 0
    assert [path.rsplit("/", 1)[-1] for path in queried] == ["part-00002.parquet"]
    assert len(gzip.decompress((fake_s3 / f"bucket/runs/x/ol_dump_{UPTO}.txt.gz").read_bytes()).splitlines()) == 8
