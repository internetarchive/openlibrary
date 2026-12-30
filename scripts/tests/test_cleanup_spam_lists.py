import gzip
import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
import web

from scripts import cleanup_spam_lists


def write_dump(path, rows):
    with gzip.open(path, "wt", encoding="utf-8") as dump:
        dump.write("\n".join(rows))


def dump_row(key, record):
    return f"1\t{key}\t0\t0\t{json.dumps(record)}"


def test_process_dump_prints_only_spam_lists_without_seeds(tmp_path, capsys):
    dump_path = tmp_path / "lists.txt.gz"
    write_dump(
        dump_path,
        [
            dump_row("/people/alice/lists/OL1L", {"name": "CASINO", "seeds": []}),
            dump_row("/people/bob/lists/OL2L", {"name": "casino", "seeds": [{"key": "/works/OL1W"}]}),
            dump_row("/people/carol/lists/OL3L", {"name": "Reading list", "seeds": []}),
            dump_row("/people/dave/lists/OL4L", {"name": "casino"}),
            "short\trow",
        ],
    )

    cleanup_spam_lists.process_dump(str(dump_path), ["casino"])

    assert capsys.readouterr().out == "/people/alice/lists/OL1L\n/people/dave/lists/OL4L\n"


def test_process_dump_rejects_invalid_spam_regex(tmp_path):
    dump_path = tmp_path / "lists.txt.gz"
    write_dump(dump_path, [dump_row("/people/alice/lists/OL1L", {"name": "casino", "seeds": []})])

    with pytest.raises(ValueError, match="Invalid spam-word regex"):
        cleanup_spam_lists.process_dump(str(dump_path), ["("])


def test_process_dump_reports_invalid_json_line(tmp_path, capsys):
    dump_path = tmp_path / "lists.txt.gz"
    write_dump(dump_path, ['1\t/people/alice/lists/OL1L\t0\t0\t{"name":"casino", invalid}'])

    with pytest.raises(ValueError, match="line 1"):
        cleanup_spam_lists.process_dump(str(dump_path), ["casino"])

    assert capsys.readouterr().out == ""


def test_delete_list_rejects_non_list_keys():
    with pytest.raises(ValueError, match="Refusing to delete"):
        cleanup_spam_lists.delete_list("/works/OL1W")

    with pytest.raises(ValueError, match="Refusing to delete"):
        cleanup_spam_lists.delete_list("/people/alice/lists/OL1L\n")


def test_delete_list_evicts_preview_and_owner_list_caches(monkeypatch):
    deleted_cache_keys = []
    evicted_users = []
    saved_documents = []
    shared_cache = SimpleNamespace(delete=deleted_cache_keys.append)
    cache = SimpleNamespace(shared_cache=lambda: shared_cache)
    fake_site = SimpleNamespace(save=lambda doc, **kwargs: saved_documents.append((doc, kwargs)))

    monkeypatch.setattr(cleanup_spam_lists, "cache", cache)
    monkeypatch.setattr(cleanup_spam_lists, "evict_user_lists", evicted_users.append)
    monkeypatch.setattr(cleanup_spam_lists, "RunAs", lambda _username: nullcontext())
    monkeypatch.setattr(cleanup_spam_lists, "site", SimpleNamespace(get=lambda: fake_site))
    monkeypatch.setattr(cleanup_spam_lists.web, "ctx", web.storage(ip=None))

    cleanup_spam_lists.delete_list("/people/alice/lists/OL12L")

    assert deleted_cache_keys == ["core.patron_lists./people/alice/lists/OL12L"]
    assert evicted_users == ["/people/alice"]
    assert saved_documents == [
        (
            {"key": "/people/alice/lists/OL12L", "type": {"key": "/type/delete"}},
            {"action": "delete-list", "comment": "Delete suspected spam list"},
        )
    ]
