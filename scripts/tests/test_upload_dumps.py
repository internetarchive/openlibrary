import sys
import types
from unittest.mock import MagicMock

import pytest

# The script imports _init_path (for its side effect), which only works from the scripts directory.
sys.modules["_init_path"] = MagicMock()

import scripts.upload_dumps as upload_module
from scripts.tests.test_dump_tables_duckdb import fake_s3  # noqa: F401 a fixture
from scripts.upload_dumps import main, plan

DATE = "2026-12-21"
DUCKDB = {
    "ol_cdump.txt.gz": 500,
    f"ol_dump_{DATE}.txt.gz": 300,
    f"ol_dump_editions_{DATE}.txt.gz": 200,
    f"ol_dump_authors_{DATE}.txt.gz": 10,
    "ol_dump_2026-11-21.txt.gz": 1,
    f"ol_dump_reading-log_{DATE}.txt.gz": 99,
    "something_else.txt": 2,
}
RUN = {f"ol_dump_reading-log_{DATE}.txt.gz": 40, f"ol_dump_wikidata_{DATE}.txt.gz": 50, "unrelated.gz": 3}


@pytest.mark.parametrize(("test", "prefix", "collection"), [(False, "", "ol_exports"), (True, "test_", "test_collection")])
def test_plan_puts_the_dump_and_the_tables_in_one_item_and_the_cdump_in_another(test, prefix, collection):
    items = plan(DATE, RUN, DUCKDB, test)
    assert sorted(items) == [f"{prefix}ol_cdump_{DATE}", f"{prefix}ol_dump_{DATE}"]
    assert items[f"{prefix}ol_cdump_{DATE}"]["files"] == [(f"ol_cdump_{DATE}.txt.gz", "duckdb/ol_cdump.txt.gz", 500)]
    assert [name for name, _, _ in items[f"{prefix}ol_dump_{DATE}"]["files"]] == [
        f"ol_dump_{DATE}.txt.gz",
        f"ol_dump_authors_{DATE}.txt.gz",
        f"ol_dump_editions_{DATE}.txt.gz",
        f"ol_dump_reading-log_{DATE}.txt.gz",
        f"ol_dump_wikidata_{DATE}.txt.gz",
    ]
    assert (f"ol_dump_reading-log_{DATE}.txt.gz", f"ol_dump_reading-log_{DATE}.txt.gz", 40) in items[f"{prefix}ol_dump_{DATE}"]["files"]
    assert items[f"{prefix}ol_dump_{DATE}"]["metadata"] == {"collection": collection, "year": "2026", "format": "Data"}


def test_a_dry_run_prints_the_plan_and_uploads_nothing(monkeypatch, capsys):
    monkeypatch.setattr(upload_module, "listing", lambda prefix: DUCKDB if prefix.endswith("/duckdb") else RUN)
    monkeypatch.setattr(upload_module, "upload_item", lambda *args: pytest.fail("a dry run must not upload"))
    assert main(DATE, "s3://bucket/runs/x", "test", upload=False) == 0
    out = capsys.readouterr().out
    assert f"test_ol_dump_{DATE}" in out
    assert f"ol_cdump_{DATE}.txt.gz  500 bytes" in out
    assert "dry run" in out


def test_an_empty_run_fails(monkeypatch):
    monkeypatch.setattr(upload_module, "listing", lambda prefix: {})
    assert main(DATE, "s3://bucket/runs/x", "test", upload=False) == 1


@pytest.fixture
def cdump_in_the_bucket(monkeypatch, fake_s3):  # noqa: F811
    """A 5-byte ol_cdump.txt.gz in a fake bucket, listed as having `size` bytes, and the keys; returns the size to list."""
    monkeypatch.setenv("IA_ACCESS_KEY_ID", "access")
    monkeypatch.setenv("IA_SECRET_ACCESS_KEY", "secret")
    (fake_s3 / "bucket/runs/x/duckdb").mkdir(parents=True)
    (fake_s3 / "bucket/runs/x/duckdb/ol_cdump.txt.gz").write_bytes(b"c" * 5)

    def listed(size, upload):
        monkeypatch.setitem(sys.modules, "internetarchive", types.SimpleNamespace(upload=upload))
        monkeypatch.setattr(upload_module, "listing", lambda prefix: {"ol_cdump.txt.gz": size} if prefix.endswith("/duckdb") else {})

    return listed


def test_upload_sends_each_file_with_the_metadata_and_keys(cdump_in_the_bucket):
    calls = []

    def fake_upload(identifier, **kwargs):
        calls.append((identifier, kwargs["metadata"], list(kwargs["files"]), kwargs["access_key"], kwargs["secret_key"], kwargs["checksum"]))
        return [types.SimpleNamespace(status_code=200)]

    cdump_in_the_bucket(5, fake_upload)
    assert main(DATE, "s3://bucket/runs/x", "test", upload=True) == 0
    assert calls == [
        (f"test_ol_cdump_{DATE}", {"collection": "test_collection", "year": "2026", "format": "Data"}, [f"ol_cdump_{DATE}.txt.gz"], "access", "secret", True)
    ]


def test_upload_fails_if_the_copy_is_the_wrong_size(cdump_in_the_bucket):
    cdump_in_the_bucket(7, lambda *a, **k: pytest.fail("should not upload"))
    with pytest.raises(RuntimeError, match="after the copy"):
        main(DATE, "s3://bucket/runs/x", "test", upload=True)


@pytest.mark.parametrize(("status", "fails"), [(None, False), (403, True)])
def test_a_file_already_in_the_item_is_not_an_error_but_a_refused_one_is(cdump_in_the_bucket, status, fails):
    # a file already in the item with the same checksum gives an empty response with no status code
    cdump_in_the_bucket(5, lambda *a, **k: [types.SimpleNamespace(status_code=status)])
    if fails:
        with pytest.raises(RuntimeError, match="did not take"):
            main(DATE, "s3://bucket/runs/x", "test", upload=True)
    else:
        assert main(DATE, "s3://bucket/runs/x", "test", upload=True) == 0
