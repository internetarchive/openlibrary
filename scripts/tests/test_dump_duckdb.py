import gzip
import sys
from unittest.mock import MagicMock

import pytest

# The script imports _init_path (for its side effect), which only works from the scripts directory.
sys.modules["_init_path"] = MagicMock()

from scripts.dump_duckdb import files, main


def lines(path):
    return gzip.decompress(path.read_bytes()).decode().splitlines()


def test_files_name_every_type():
    assert list(files("2026-12-21")) == [
        "ol_dump_2026-12-21.txt.gz",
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
    ]
    path = tmp_path / "cdump.txt.gz"
    path.write_bytes(gzip.compress("".join("\t".join(map(str, row)) + "\n" for row in rows).encode()))
    return path


def test_keeps_the_latest_revision_and_splits_by_type(cdump, tmp_path):
    reference = tmp_path / "reference"
    store = tmp_path / "store"
    reference.mkdir()
    store.mkdir()
    for name in files("2026-12-21"):
        (reference / name).write_bytes(gzip.compress(b""))
    assert main("2026-12-21", str(cdump), str(store), str(reference)) == 1  # the empty reference differs

    assert sorted(lines(store / "ol_dump_2026-12-21.txt.gz")) == [
        "/type/edition\t/books/OL2M\t1\t2026-01-01T00:00:00\t{}",
        "/type/language\t/languages/en\t1\t2026-01-01T00:00:00\t{}",
        '/type/work\t/works/OL1W\t3\t2026-03-01T00:00:00\t{"v": 3}',
    ]
    assert lines(store / "ol_dump_works_2026-12-21.txt.gz") == ['/type/work\t/works/OL1W\t3\t2026-03-01T00:00:00\t{"v": 3}']
    assert lines(store / "ol_dump_other_2026-12-21.txt.gz") == ["/type/language\t/languages/en\t1\t2026-01-01T00:00:00\t{}"]
    assert lines(store / "ol_dump_authors_2026-12-21.txt.gz") == []


def test_same_files_pass(cdump, tmp_path):
    store = tmp_path / "store"
    store.mkdir()
    reference = tmp_path / "reference"
    reference.mkdir()
    main("2026-12-21", str(cdump), str(reference), str(store))
    assert main("2026-12-21", str(cdump), str(store), str(reference)) == 0
