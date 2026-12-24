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
    "something_else.txt": 2,
}
RUN = {f"ol_dump_reading-log_{DATE}.txt.gz": 40, f"ol_dump_wikidata_{DATE}.txt.gz": 50, "unrelated.gz": 3}


def test_plan_puts_the_dump_and_the_tables_in_one_item_and_the_cdump_in_another():
    items = plan(DATE, RUN, DUCKDB, "real")
    assert sorted(items) == [f"ol_cdump_{DATE}", f"ol_dump_{DATE}"]
    assert items[f"ol_cdump_{DATE}"]["files"] == [(f"ol_cdump_{DATE}.txt.gz", "duckdb/ol_cdump.txt.gz", 500)]
    assert [name for name, _, _ in items[f"ol_dump_{DATE}"]["files"]] == [
        f"ol_dump_{DATE}.txt.gz",
        f"ol_dump_authors_{DATE}.txt.gz",
        f"ol_dump_editions_{DATE}.txt.gz",
        f"ol_dump_reading-log_{DATE}.txt.gz",
        f"ol_dump_wikidata_{DATE}.txt.gz",
    ]
    assert items[f"ol_dump_{DATE}"]["metadata"] == {"collection": "ol_exports", "year": "2026", "format": "Data"}


def test_plan_for_a_test_uses_the_test_collection_and_test_identifiers():
    items = plan(DATE, RUN, DUCKDB, "test")
    assert sorted(items) == [f"test_ol_cdump_{DATE}", f"test_ol_dump_{DATE}"]
    assert {item["metadata"]["collection"] for item in items.values()} == {"test_collection"}


def test_plan_without_a_cdump_has_only_the_dump_item():
    assert sorted(plan(DATE, RUN, {k: v for k, v in DUCKDB.items() if k != "ol_cdump.txt.gz"}, "real")) == [f"ol_dump_{DATE}"]


def test_plan_refuses_another_target():
    with pytest.raises(ValueError, match="test or real"):
        plan(DATE, RUN, DUCKDB, "prod")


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


def test_upload_sends_each_file_with_the_metadata_and_keys(monkeypatch, fake_s3):  # noqa: F811
    monkeypatch.setenv("IA_ACCESS_KEY_ID", "access")
    monkeypatch.setenv("IA_SECRET_ACCESS_KEY", "secret")
    (fake_s3 / "bucket/runs/x/duckdb").mkdir(parents=True)
    (fake_s3 / "bucket/runs/x/duckdb/ol_cdump.txt.gz").write_bytes(b"c" * 5)
    calls = []

    def fake_upload(identifier, **kwargs):
        calls.append((identifier, kwargs["metadata"], list(kwargs["files"]), kwargs["access_key"], kwargs["secret_key"], kwargs["checksum"]))
        return [types.SimpleNamespace(status_code=200)]

    monkeypatch.setitem(sys.modules, "internetarchive", types.SimpleNamespace(upload=fake_upload))
    monkeypatch.setattr(upload_module, "listing", lambda prefix: {"ol_cdump.txt.gz": 5} if prefix.endswith("/duckdb") else {})
    assert main(DATE, "s3://bucket/runs/x", "test", upload=True) == 0
    assert calls == [
        (f"test_ol_cdump_{DATE}", {"collection": "test_collection", "year": "2026", "format": "Data"}, [f"ol_cdump_{DATE}.txt.gz"], "access", "secret", True)
    ]


def test_upload_fails_if_the_copy_is_the_wrong_size(monkeypatch, fake_s3):  # noqa: F811
    monkeypatch.setenv("IA_ACCESS_KEY_ID", "a")
    monkeypatch.setenv("IA_SECRET_ACCESS_KEY", "b")
    (fake_s3 / "bucket/runs/x/duckdb").mkdir(parents=True)
    (fake_s3 / "bucket/runs/x/duckdb/ol_cdump.txt.gz").write_bytes(b"cc")
    monkeypatch.setitem(sys.modules, "internetarchive", types.SimpleNamespace(upload=lambda *a, **k: pytest.fail("should not upload")))
    monkeypatch.setattr(upload_module, "listing", lambda prefix: {"ol_cdump.txt.gz": 5} if prefix.endswith("/duckdb") else {})
    with pytest.raises(RuntimeError, match="after the copy"):
        main(DATE, "s3://bucket/runs/x", "test", upload=True)


def test_a_file_already_in_the_item_is_not_an_error(monkeypatch, fake_s3):  # noqa: F811
    monkeypatch.setenv("IA_ACCESS_KEY_ID", "a")
    monkeypatch.setenv("IA_SECRET_ACCESS_KEY", "b")
    (fake_s3 / "bucket/runs/x/duckdb").mkdir(parents=True)
    (fake_s3 / "bucket/runs/x/duckdb/ol_cdump.txt.gz").write_bytes(b"ccccc")
    monkeypatch.setitem(sys.modules, "internetarchive", types.SimpleNamespace(upload=lambda *a, **k: [types.SimpleNamespace(status_code=None)]))
    monkeypatch.setattr(upload_module, "listing", lambda prefix: {"ol_cdump.txt.gz": 5} if prefix.endswith("/duckdb") else {})
    assert main(DATE, "s3://bucket/runs/x", "test", upload=True) == 0


def test_a_refused_file_is_an_error(monkeypatch, fake_s3):  # noqa: F811
    monkeypatch.setenv("IA_ACCESS_KEY_ID", "a")
    monkeypatch.setenv("IA_SECRET_ACCESS_KEY", "b")
    (fake_s3 / "bucket/runs/x/duckdb").mkdir(parents=True)
    (fake_s3 / "bucket/runs/x/duckdb/ol_cdump.txt.gz").write_bytes(b"ccccc")
    monkeypatch.setitem(sys.modules, "internetarchive", types.SimpleNamespace(upload=lambda *a, **k: [types.SimpleNamespace(status_code=403)]))
    monkeypatch.setattr(upload_module, "listing", lambda prefix: {"ol_cdump.txt.gz": 5} if prefix.endswith("/duckdb") else {})
    with pytest.raises(RuntimeError, match="did not take"):
        main(DATE, "s3://bucket/runs/x", "test", upload=True)
