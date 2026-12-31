import gzip
import json
import sys
from unittest.mock import MagicMock

import duckdb
import pytest

# The script imports _init_path (for its side effect), which only works from the scripts directory.
sys.modules["_init_path"] = MagicMock()

import scripts.cdump_duckdb as cdump_module
from scripts.cdump_duckdb import cdump_query, main
from scripts.tests.test_dump_tables_duckdb import fake_s3  # noqa: F401 a fixture


def doc(key, type_key="/type/work", revision=1, modified="2026-01-02 03:04:05.000001", **extra):
    return json.dumps({"key": key, "type": {"key": type_key}, "revision": revision, "last_modified": {"type": "/type/datetime", "value": modified}, **extra})


def escape(text):
    """Postgres's text format."""
    return text.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")


def run(tmp_path, docs, upto="2026-06-15"):
    path = tmp_path / "data.txt.gz"
    path.write_bytes(gzip.compress("".join(f"{i}\t1\t{escape(d)}\n" for i, d in enumerate(docs)).encode()))
    return [[str(column) for column in row] for row in duckdb.connect().sql(cdump_query(str(path), upto)).fetchall()]


def run_parquet(tmp_path, docs, upto="2026-06-15", max_lines=0):
    directory = tmp_path / "data"
    directory.mkdir()
    con = duckdb.connect()
    con.execute("CREATE TABLE data (thing_id BIGINT, revision BIGINT, data VARCHAR)")
    con.executemany("INSERT INTO data VALUES (?, 1, ?)", list(enumerate(docs)))
    con.execute(f"COPY data TO '{directory}/part-00000.parquet' (FORMAT parquet)")
    return [[str(column) for column in row] for row in con.sql(cdump_query(f"{directory}/", upto, max_lines)).fetchall()]


def test_parquet_input_gives_the_same_lines_as_the_gzip_dump(tmp_path):
    docs = [
        doc("/a/OL1A", "/type/author", name="x", created={"value": "2020-01-02 03:04:05.5", "type": "/type/datetime"}),
        doc("/works/OL1W", notes='say "key": "/a/OL1A"\nand a \\ backslash\tand a tab'),
        doc("/admin/x"),
    ]
    assert sorted(run_parquet(tmp_path, docs)) == sorted(run(tmp_path, docs))


def test_main_writes_the_cdump_from_parquet(tmp_path):
    docs = [doc("/works/OL1W"), doc("/works/OL2W", revision=2), doc("/admin/x")]
    run_parquet(tmp_path, docs)
    target = tmp_path / "ol_cdump.txt.gz"
    assert main("2026-06-15", f"{tmp_path / 'data'}/", str(target), None, 0, False) == 0
    assert sorted(line.split("\t")[1] for line in gzip.decompress(target.read_bytes()).decode().splitlines()) == ["/works/OL1W", "/works/OL2W"]


def write_parquet_files(directory, docs, per_file):
    directory.mkdir()
    con = duckdb.connect()
    con.execute("CREATE TABLE data (thing_id BIGINT, revision BIGINT, data VARCHAR)")
    con.executemany("INSERT INTO data VALUES (?, 1, ?)", list(enumerate(docs)))
    for number, start in enumerate(range(0, len(docs), per_file)):
        con.execute(
            f"COPY (SELECT * FROM data WHERE thing_id >= {start} AND thing_id < {start + per_file}) TO '{directory}/part-{number:05d}.parquet' (FORMAT parquet)"
        )


def test_main_reads_each_parquet_file_in_turn(tmp_path):
    write_parquet_files(tmp_path / "data", [doc(f"/works/OL{n}W") for n in range(7)], 3)
    target = tmp_path / "ol_cdump.txt.gz"
    assert main("2026-06-15", f"{tmp_path / 'data'}/", str(target), None, 0, False) == 0
    keys = sorted(line.split("\t")[1] for line in gzip.decompress(target.read_bytes()).decode().splitlines())
    assert keys == [f"/works/OL{n}W" for n in range(7)]


def test_main_with_max_lines_reads_only_the_first_parquet_file(tmp_path):
    write_parquet_files(tmp_path / "data", [doc(f"/works/OL{n}W") for n in range(7)], 3)
    target = tmp_path / "ol_cdump.txt.gz"
    assert main("2026-06-15", f"{tmp_path / 'data'}/", str(target), None, 2, False) == 0
    assert len(gzip.decompress(target.read_bytes()).decode().splitlines()) == 2


def test_several_parquet_files_at_once_give_the_whole_cdump(tmp_path, monkeypatch):
    monkeypatch.setenv("OL_DUCKDB_FILES_AT_ONCE", "3")
    write_parquet_files(tmp_path / "data", [doc(f"/works/OL{n}W") for n in range(20)], 3)
    target = tmp_path / "ol_cdump.txt.gz"
    assert main("2026-06-15", f"{tmp_path / 'data'}/", str(target), None, 0, False) == 0
    keys = sorted(line.split("\t")[1] for line in gzip.decompress(target.read_bytes()).decode().splitlines())
    assert keys == sorted(f"/works/OL{n}W" for n in range(20))


def test_a_parquet_run_that_failed_resumes_after_its_last_saved_file(tmp_path, monkeypatch, fake_s3):  # noqa: F811
    monkeypatch.setenv("OL_DUCKDB_FILES_AT_ONCE", "1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "x")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "x")
    write_parquet_files(tmp_path / "data", [doc(f"/works/OL{n}W") for n in range(7)], 3)
    target = "s3://bucket/runs/x/ol_cdump.txt.gz"
    queried = []
    real = cdump_query

    def flaky(path, upto, max_lines=0):
        queried.append(path)
        if len(queried) == 3:
            raise duckdb.Error("the pod went away")
        return real(path, upto, max_lines)

    monkeypatch.setattr(cdump_module, "cdump_query", flaky)
    with pytest.raises(duckdb.Error, match="went away"):
        main("2026-06-15", f"{tmp_path / 'data'}/", target, None, 0, False)

    queried.clear()
    monkeypatch.setattr(cdump_module, "cdump_query", lambda path, upto, max_lines=0: queried.append(path) or real(path, upto, max_lines))
    assert main("2026-06-15", f"{tmp_path / 'data'}/", target, None, 0, False) == 0
    assert [path.rsplit("/", 1)[-1] for path in queried] == ["part-00002.parquet"]  # files 0 and 1 were saved
    assert len(gzip.decompress((fake_s3 / "bucket/runs/x/ol_cdump.txt.gz").read_bytes()).splitlines()) == 7


def test_parquet_input_stops_at_max_lines(tmp_path):
    docs = [doc(f"/works/OL{n}W") for n in range(5)]
    assert len(run_parquet(tmp_path, docs, max_lines=2)) == 2


def test_old_prefixes_and_datetimes_are_rewritten(tmp_path):
    old = doc(
        "/a/OL1A",
        "/type/author",
        name="x",
        works=[{"key": "/b/OL2M"}],
        created={"value": "2020-01-02 03:04:05.5", "type": "/type/datetime"},
    )
    [[type_key, key, revision, timestamp, body]] = run(tmp_path, [old])
    assert (type_key, key, revision, timestamp) == ("/type/author", "/authors/OL1A", "1", "2026-01-02T03:04:05.000001")
    assert json.loads(body) == {
        "key": "/authors/OL1A",
        "type": {"key": "/type/author"},
        "revision": 1,
        "last_modified": {"type": "/type/datetime", "value": "2026-01-02T03:04:05.000001"},
        "name": "x",
        "works": [{"key": "/books/OL2M"}],
        "created": {"value": "2020-01-02T03:04:05.5", "type": "/type/datetime"},
    }


def test_text_that_looks_like_a_key_is_left_alone(tmp_path):
    text = 'say "key": "/a/OL1A"\nand a \\ backslash\tand a tab'
    [[*_, body]] = run(tmp_path, [doc("/works/OL1W", notes=text)])
    assert json.loads(body)["notes"] == text


def test_filters(tmp_path):
    docs = [
        doc("/works/OL1W"),
        doc("/people/ray", "/type/user"),
        doc("/people/ray/lists/OL5L", "/type/list"),
        doc("/people/ray/lists/notalist", "/type/page"),
        doc("/user/ray", "/type/user"),
        doc("/admin/x", "/type/page"),
        doc("/scan_record/x", "/type/page"),
        doc("/old/x", "/type/page"),
        doc("no-slash", "/type/page"),
        doc("/works/OL2W", modified="2026-06-15 00:00:00"),
        doc("/works/OL3W", modified="2026-06-16 00:00:00"),
    ]
    keys = [row[1] for row in run(tmp_path, docs)]
    assert keys == ["/works/OL1W", "/people/ray/lists/OL5L", "/works/OL2W"]


def test_the_row_id_is_left_out(tmp_path):
    iso = "2026-01-02T03:04:05"
    last = doc("/works/OL1W", modified=iso)[:-1] + ', "id": 7}'
    first = '{"id": 12, ' + doc("/works/OL2W", modified=iso)[1:]
    middle = doc("/works/OL3W", modified=iso, notes="x").replace('"revision"', '"id": 345, "revision"')
    nested = doc("/works/OL4W", modified=iso, links=[{"id": 9, "url": "u"}])
    bodies = [row[-1] for row in run(tmp_path, [last, first, middle, nested])]
    assert bodies[:2] == [doc("/works/OL1W", modified=iso), doc("/works/OL2W", modified=iso)]
    assert bodies[2] == doc("/works/OL3W", modified=iso, notes="x")
    assert bodies[3] == nested


def test_a_chunked_run_writes_the_same_lines_as_one_chunk(tmp_path, monkeypatch):
    docs = [doc(f"/works/OL{i}W", revision=i) for i in range(1, 8)]
    source = tmp_path / "data.txt.gz"
    source.write_bytes(gzip.compress("".join(f"{i}\t1\t{escape(d)}\n" for i, d in enumerate(docs)).encode()))

    def written(chunk_rows):
        monkeypatch.setenv("OL_DUCKDB_CHUNK_ROWS", str(chunk_rows))
        target = tmp_path / f"cdump_{chunk_rows}.txt.gz"
        assert main("2026-06-15", str(source), str(target), None, 0, False) == 0
        return sorted(gzip.decompress(target.read_bytes()).decode().splitlines())

    one, several = written(100), written(2)
    assert len(one) == 7
    assert several == one


def test_a_document_longer_than_the_default_line_limit_is_read(tmp_path):
    [[*_, body]] = run(tmp_path, [doc("/books/OL1M", "/type/edition", notes="x" * 5_000_000)])
    assert len(body) > 5_000_000


def test_a_run_that_failed_resumes_after_its_last_saved_chunk(tmp_path, monkeypatch, fake_s3):  # noqa: F811
    monkeypatch.setenv("OL_DUCKDB_CHUNK_ROWS", "2")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "x")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "x")
    source = fake_s3 / "bucket/runs/x/data.txt.gz"
    source.parent.mkdir(parents=True)
    source.write_bytes(gzip.compress("".join(f"{i}\t1\t{escape(doc(f'/works/OL{i}W', revision=i))}\n" for i in range(1, 8)).encode()))
    target = "s3://bucket/runs/x/ol_cdump.txt.gz"
    queried = []
    real = cdump_query

    def flaky(path, upto):
        queried.append(1)
        if len(queried) == 3:
            raise duckdb.Error("the pod went away")
        return real(path, upto)

    monkeypatch.setattr(cdump_module, "cdump_query", flaky)
    with pytest.raises(duckdb.Error, match="went away"):
        main("2026-06-15", "s3://bucket/runs/x/data.txt.gz", target, None, 0, False)
    assert not (fake_s3 / "bucket/runs/x/ol_cdump.txt.gz").exists()

    queried.clear()
    monkeypatch.setattr(cdump_module, "cdump_query", lambda path, upto: queried.append(1) or real(path, upto))
    assert main("2026-06-15", "s3://bucket/runs/x/data.txt.gz", target, None, 0, False) == 0
    assert len(queried) == 2  # chunks 2 and 3 of 4; 0 and 1 were saved
    assert len(gzip.decompress((fake_s3 / "bucket/runs/x/ol_cdump.txt.gz").read_bytes()).splitlines()) == 7
    assert not (fake_s3 / "bucket/runs/x/ol_cdump.txt.gz.parts-2").exists()


def test_chunks_saved_with_another_chunk_size_are_not_reused(tmp_path, monkeypatch, fake_s3):  # noqa: F811
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "x")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "x")
    source = tmp_path / "data.txt.gz"
    source.write_bytes(gzip.compress("".join(f"{i}\t1\t{escape(doc(f'/works/OL{i}W', revision=i))}\n" for i in range(1, 8)).encode()))
    target = "s3://bucket/runs/x/ol_cdump.txt.gz"
    stale = fake_s3 / "bucket/runs/x/ol_cdump.txt.gz.parts-5"
    (stale / "000000").mkdir(parents=True)
    (stale / "000000/data_0.csv.gz").write_bytes(gzip.compress(b"stale\n"))
    (stale / "000000.done").write_bytes(b"")
    monkeypatch.setenv("OL_DUCKDB_CHUNK_ROWS", "2")
    assert main("2026-06-15", str(source), target, None, 0, False) == 0
    assert b"stale" not in gzip.decompress((fake_s3 / "bucket/runs/x/ol_cdump.txt.gz").read_bytes())
