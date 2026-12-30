import gzip
import re
import subprocess
import sys
from datetime import date
from unittest.mock import MagicMock

import duckdb
import pytest

# The script imports _init_path (for its side effect), which only works from the scripts directory.
sys.modules["_init_path"] = MagicMock()

from scripts.drain_pageviews import limit_resources, pod_memory_limit
from scripts.dump_tables import LocalGzipWriter, S3GzipWriter
from scripts.dump_tables_duckdb import (
    compare,
    finished_chunks,
    judge,
    publish,
    publish_saved,
    read_chunks,
    save_chunk,
    show,
    upload,
    write,
    write_empty_gzip,
)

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
    assert compare(con, "covers-metadata", reference, same) == (3, 3, 0, 0, [], [])
    assert compare(con, "covers-metadata", reference, other) == (3, 3, 1, 1, [("4", "5", "6", "2026-01-02")], [("9", "9", "9", "2026-01-09")])


def test_compare_reads_a_row_longer_than_the_default_line_limit(con, tmp_path):
    long_row = file(tmp_path, "a.txt.gz", ["1\t2\t3\t" + "x" * 5_000_000])
    assert compare(con, "covers-metadata", long_row, long_row) == (1, 1, 0, 0, [], [])


def test_compare_tells_an_empty_string_from_null(con, tmp_path):
    empty_string = file(tmp_path, "a.txt.gz", ['Q1\t""\t'])
    null = file(tmp_path, "b.txt.gz", ["Q1\t\t"])
    assert compare(con, "wikidata", empty_string, null) == (1, 1, 1, 1, [("Q1", "", None)], [("Q1", None, None)])


def test_limit_resources_takes_most_of_the_pods_memory_when_none_is_set(con, monkeypatch, tmp_path):
    monkeypatch.delenv("OL_DUCKDB_MEMORY_LIMIT", raising=False)
    limit = tmp_path / "memory.max"
    limit.write_text("10000000000\n")
    monkeypatch.setattr("scripts.drain_pageviews.pod_memory_limit", lambda: pod_memory_limit(str(limit)))
    limit_resources(con)
    assert con.execute("SELECT value FROM duckdb_settings() WHERE name = 'memory_limit'").fetchone()[0].startswith("6.5")


def test_pod_memory_limit_is_none_without_a_limit(tmp_path):
    unlimited = tmp_path / "memory.max"
    unlimited.write_text("max\n")
    assert pod_memory_limit(str(unlimited)) is None
    assert pod_memory_limit(str(tmp_path / "missing")) is None


def test_limit_resources(con, monkeypatch, tmp_path):
    monkeypatch.setenv("OL_DUCKDB_MEMORY_LIMIT", "1GB")
    monkeypatch.setenv("OL_DUCKDB_TEMP_DIRECTORY", str(tmp_path / "spill"))
    monkeypatch.setenv("OL_DUCKDB_THREADS", "2")
    limit_resources(con)
    settings = dict(con.execute("SELECT name, value FROM duckdb_settings() WHERE name IN ('memory_limit', 'threads', 'temp_directory')").fetchall())
    assert settings["memory_limit"].startswith("953.6")
    assert settings["threads"] == "2"
    assert settings["temp_directory"] == str(tmp_path / "spill")


def test_write_joins_the_threads_files_into_one_gzip_file(con, monkeypatch, tmp_path):
    monkeypatch.setenv("OL_DUCKDB_TEMP_DIRECTORY", str(tmp_path / "spill"))
    con.execute("CREATE TABLE pg.public.cover (id INT, width INT, height INT, created TIMESTAMP)")
    con.execute("INSERT INTO pg.public.cover SELECT i, 1, 2, '2026-01-01' FROM range(200000) r(i)")
    write(con, "covers-metadata", "pg", UPTO, str(tmp_path / "out.txt.gz"))
    rows = text(tmp_path / "out.txt.gz").splitlines()
    assert sorted(rows, key=lambda row: int(row.split("\t")[0])) == [f"{i}\t1\t2\t2026-01-01" for i in range(200000)]
    assert not any((tmp_path / "spill").iterdir())


def test_write_uploads_to_s3_with_rclone(con, monkeypatch, tmp_path):
    rclone = tmp_path / "rclone"
    rclone.write_text('#!/bin/sh\necho "$@" > "$(dirname "$0")/args"\ncat > "$(dirname "$0")/body.gz"\n')
    rclone.chmod(0o755)
    monkeypatch.setenv("RCLONE", str(rclone))
    monkeypatch.setenv("AWS_ENDPOINT_URL", "http://s3.example:80")
    con.execute("CREATE TABLE pg.public.cover (id INT, width INT, height INT, created TIMESTAMP)")
    con.execute("INSERT INTO pg.public.cover VALUES (1, 2, 3, '2026-01-01')")
    write(con, "covers-metadata", "pg", UPTO, "s3://bucket/runs/x/ol_dump_covers-metadata.txt.gz")
    assert (tmp_path / "args").read_text().strip() == "rcat :s3:bucket/runs/x/ol_dump_covers-metadata.txt.gz"
    assert text(tmp_path / "body.gz") == "1\t2\t3\t2026-01-01\n"


@pytest.mark.parametrize(
    ("only_old", "only_new", "ratio", "fails"),
    [(0, 0, 0, False), (1, 0, 0, True), (0, 1, 0, True), (10, 3, 0.001, False), (3, 10, 0.001, False), (11, 0, 0.001, True), (0, 11, 0.001, True)],
)
def test_judge_allows_a_share_of_the_larger_side(only_old, only_new, ratio, fails):
    # 10,000 rows, so 0.1% is 10 rows: the larger of the two sides counts, and the limit itself is allowed
    assert judge(10000, 10000, only_old, only_new, ratio)[1] is fails


def test_judge_words(capsys):
    assert judge(100, 100, 0, 0, 0.5)[0] == "same"
    assert judge(100, 100, 5, 0, 0.5)[0] == "5 rows differ, within the allowed share"
    assert judge(100, 100, 60, 0, 0.5)[0] == "60 rows differ: DIFFERENT"


def test_write_to_s3_without_rclone_fails_the_table_not_the_run(con, monkeypatch, tmp_path):
    monkeypatch.setenv("RCLONE", str(tmp_path / "no-such-rclone"))
    monkeypatch.setenv("AWS_ENDPOINT_URL", "http://s3.example:80")
    con.execute("CREATE TABLE pg.public.cover (id INT, width INT, height INT, created TIMESTAMP)")
    con.execute("INSERT INTO pg.public.cover VALUES (1, 2, 3, '2026-01-01')")
    with pytest.raises(duckdb.Error, match=re.escape("upload to s3://bucket/x.gz failed")):
        write(con, "covers-metadata", "pg", UPTO, "s3://bucket/x.gz")


def test_write_to_s3_without_endpoint_fails_the_table_not_the_run(con, monkeypatch):
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    con.execute("CREATE TABLE pg.public.cover (id INT, width INT, height INT, created TIMESTAMP)")
    con.execute("INSERT INTO pg.public.cover VALUES (1, 2, 3, '2026-01-01')")
    with pytest.raises(duckdb.Error, match="AWS_ENDPOINT_URL"):
        write(con, "covers-metadata", "pg", UPTO, "s3://bucket/x.gz")


def test_show_cuts_long_values():
    assert show([("a", 1, "x" * 300)]) == str([("a", 1, "x" * 200 + "…")])


@pytest.fixture
def fake_s3(monkeypatch, tmp_path):
    """An rclone over a local directory: lsf, cat, rcat, size and purge on :s3:<bucket>/<key>."""
    root = tmp_path / "s3"
    root.mkdir()
    rclone = tmp_path / "rclone"
    rclone.write_text(
        f"""#!/bin/sh
r={root}
cmd=$1; shift
while [ "${{1#--}}" != "$1" ]; do shift; done
path=$r/${{1#:s3:}}
case $cmd in
  lsf) cd "$path" && find . -type f | sed 's|^./||' ;;
  cat) cat "$path" ;;
  copyto) cp "$path" "$2" ;;
  rcat) mkdir -p "$(dirname "$path")" && cat > "$path" ;;
  purge) rm -r "$path" ;;
  deletefile) rm -f "$path" ;;
  size) echo "{{\\"bytes\\": $(wc -c < "$path" | tr -d ' ')}}" ;;
esac
"""
    )
    rclone.chmod(0o755)
    monkeypatch.setenv("RCLONE", str(rclone))
    monkeypatch.setenv("AWS_ENDPOINT_URL", "http://s3.example:80")
    return root


def test_publish_joins_the_files_into_one_gzip(tmp_path, fake_s3):
    files = []
    for i, line in enumerate(["a\n", "b\n", "c\n"]):
        files.append(tmp_path / f"data_{i}.csv.gz")
        files[-1].write_bytes(gzip.compress(line.encode()))
    publish(files, str(tmp_path / "out.gz"))
    publish(files, "s3://bucket/out.gz")
    assert gzip.decompress((tmp_path / "out.gz").read_bytes()) == b"a\nb\nc\n"
    assert gzip.decompress((fake_s3 / "bucket" / "out.gz").read_bytes()) == b"a\nb\nc\n"


def test_saved_chunks_are_listed_once_finished_and_published_in_order(tmp_path, fake_s3):
    def chunk(number, *lines):
        files = []
        for i, line in enumerate(lines):
            files.append(tmp_path / f"data_{i}.csv.gz")
            files[-1].write_bytes(gzip.compress(line.encode()))
        return files

    prefix = "s3://bucket/runs/x/cdump.txt.gz.parts"
    assert finished_chunks(prefix) == set()
    save_chunk(chunk(0, "a\n", "b\n"), 0, prefix)
    save_chunk(chunk(1, "c\n"), 1, prefix)
    upload(chunk(2, "d\n"), f"{prefix}/000002/data_0.csv.gz")  # stored, but its marker never was
    assert finished_chunks(prefix) == {0, 1}
    publish_saved(2, prefix, "s3://bucket/runs/x/cdump.txt.gz")
    assert gzip.decompress((fake_s3 / "bucket/runs/x/cdump.txt.gz").read_bytes()) == b"a\nb\nc\n"
    assert not (fake_s3 / "bucket/runs/x/cdump.txt.gz.parts").exists()


def test_publish_saved_refuses_a_missing_chunk(tmp_path, fake_s3):
    prefix = "s3://bucket/runs/x/cdump.txt.gz.parts"
    file = tmp_path / "data_0.csv.gz"
    file.write_bytes(gzip.compress(b"a\n"))
    save_chunk([file], 0, prefix)
    save_chunk([file], 2, prefix)
    with pytest.raises(duckdb.Error, match="chunks \\[1\\] are not stored"):
        publish_saved(3, prefix, "s3://bucket/runs/x/cdump.txt.gz")


def test_s3_gzip_writer_gzips_the_chunks_into_the_object(fake_s3):
    writer = S3GzipWriter("s3://bucket/runs/x/data.txt.gz")
    writer.add(b"1\ta\n2\tb\n")
    writer.add(memoryview(b"3\tc\n"))
    writer.finish()
    body = (fake_s3 / "bucket" / "runs" / "x" / "data.txt.gz").read_bytes()
    assert gzip.decompress(body) == b"1\ta\n2\tb\n3\tc\n"
    assert (writer.rows, writer.size) == (3, len(body))


def test_an_aborted_stream_leaves_no_object(fake_s3):
    writer = S3GzipWriter("s3://bucket/runs/x/data.txt.gz")
    writer.add(b"1\ta\n")
    writer.abort()
    assert not (fake_s3 / "bucket" / "runs" / "x" / "data.txt.gz").exists()


def test_local_gzip_writer_publishes_the_file_only_when_finished(tmp_path):
    target = tmp_path / "data.txt.gz"
    writer = LocalGzipWriter(str(target))
    writer.add(b"1\ta\n")
    assert not target.exists()
    writer.finish()
    assert gzip.decompress(target.read_bytes()) == b"1\ta\n"
    assert (writer.rows, writer.size) == (1, target.stat().st_size)
    assert not (tmp_path / "data.txt.gz.tmp").exists()


def test_write_empty_gzip(tmp_path):
    write_empty_gzip(str(tmp_path / "empty.gz"))
    assert gzip.decompress((tmp_path / "empty.gz").read_bytes()) == b""


def test_write_empty_gzip_to_s3(fake_s3):
    write_empty_gzip("s3://bucket/empty.gz")
    assert gzip.decompress((fake_s3 / "bucket" / "empty.gz").read_bytes()) == b""


@pytest.mark.parametrize(("code", "output"), [(1, b""), (0, b"not json"), (0, b"{}")])
def test_a_size_that_cant_be_read_doesnt_fail_the_upload(fake_s3, monkeypatch, code, output):
    real_run = subprocess.run

    def run(command, *args, **kwargs):
        if "size" in command:
            return subprocess.CompletedProcess(command, code, output, b"")
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    writer = S3GzipWriter("s3://bucket/runs/x/data.txt.gz")
    writer.add(b"1\ta\n")
    writer.finish()
    assert (fake_s3 / "bucket" / "runs" / "x" / "data.txt.gz").exists()
    assert (writer.rows, writer.size) == (1, 0)


def lines_gz(path, count):
    path.write_bytes(gzip.compress("".join(f"{i}\tx\n" for i in range(count)).encode()))
    return path


def test_read_chunks_cuts_a_gzip_file_into_chunks_one_at_a_time(tmp_path):
    source = lines_gz(tmp_path / "in.gz", 7)
    work = tmp_path / "work"
    work.mkdir()
    chunks = []
    for chunk in read_chunks(str(source), 3, work):
        chunks.append(chunk.read_text().splitlines())
    assert chunks == [["0\tx", "1\tx", "2\tx"], ["3\tx", "4\tx", "5\tx"], ["6\tx"]]
    assert list(work.iterdir()) == []


def test_read_chunks_reads_past_skipped_chunks_without_writing_them(tmp_path):
    source = lines_gz(tmp_path / "in.gz", 7)
    work = tmp_path / "work"
    work.mkdir()
    chunks = []
    for chunk in read_chunks(str(source), 3, work, skip={0, 2}):
        chunks.append(None if chunk is None else chunk.read_text().splitlines())
    assert chunks == [None, ["3\tx", "4\tx", "5\tx"], None]


def test_read_chunks_stops_at_max_lines(tmp_path):
    source = lines_gz(tmp_path / "in.gz", 7)
    work = tmp_path / "work"
    work.mkdir()
    sizes = [len(chunk.read_text().splitlines()) for chunk in read_chunks(str(source), 3, work, max_lines=4)]
    assert sizes == [3, 1]


def test_read_chunks_reads_from_s3(tmp_path, fake_s3):
    (fake_s3 / "bucket").mkdir()
    lines_gz(fake_s3 / "bucket" / "in.gz", 5)
    work = tmp_path / "work"
    work.mkdir()
    assert [len(chunk.read_text().splitlines()) for chunk in read_chunks("s3://bucket/in.gz", 2, work)] == [2, 2, 1]


def test_read_chunks_fails_on_a_truncated_file(tmp_path):
    source = tmp_path / "in.gz"
    source.write_bytes(gzip.compress(b"1\tx\n" * 1000)[:-20])
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(duckdb.Error):
        list(read_chunks(str(source), 10, work))
