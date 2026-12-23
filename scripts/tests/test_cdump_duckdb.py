import gzip
import json
import sys
from unittest.mock import MagicMock

import duckdb

# The script imports _init_path (for its side effect), which only works from the scripts directory.
sys.modules["_init_path"] = MagicMock()

from scripts.cdump_duckdb import cdump_query, main


def doc(key, type_key="/type/work", revision=1, modified="2026-01-02 03:04:05.000001", **extra):
    return json.dumps({"key": key, "type": {"key": type_key}, "revision": revision, "last_modified": {"type": "/type/datetime", "value": modified}, **extra})


def escape(text):
    """Postgres's text format."""
    return text.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")


def run(tmp_path, docs, upto="2026-06-15"):
    path = tmp_path / "data.txt.gz"
    path.write_bytes(gzip.compress("".join(f"{i}\t1\t{escape(d)}\n" for i, d in enumerate(docs)).encode()))
    return [[str(column) for column in row] for row in duckdb.connect().sql(cdump_query(str(path), upto)).fetchall()]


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
