import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from scripts.migrations import cleanup_empty_work_authors as cleanup


def malformed_entry():
    return {"type": {"key": "/type/author_role"}}


def valid_entry(key):
    return {
        "type": {"key": "/type/author_role"},
        "author": {"key": key},
    }


def test_removes_malformed_entries_and_preserves_valid_order():
    first = valid_entry("/authors/OL1A")
    second = valid_entry("/authors/OL2A")
    document = {
        "key": "/works/OL1W",
        "authors": [
            first,
            malformed_entry(),
            second,
            {"author": {}},
        ],
    }

    assert cleanup.clean_work_authors(document) is True
    assert document["authors"] == [first, second]


def test_removes_authors_property_when_all_entries_are_malformed():
    document = {
        "key": "/works/OL1W",
        "authors": [
            malformed_entry(),
            {"author": {}},
        ],
    }

    assert cleanup.clean_work_authors(document) is True
    assert "authors" not in document


def test_leaves_valid_author_entries_unchanged():
    document = {
        "key": "/works/OL1W",
        "authors": [
            valid_entry("/authors/OL1A"),
            valid_entry(""),
            valid_entry(None),
        ],
    }
    original = document.copy()

    # The existing read-time filter checks for the presence of "key",
    # not whether its value is truthy. Preserve that behavior here.
    assert cleanup.clean_work_authors(document) is False
    assert document == original


def test_leaves_missing_or_empty_authors_unchanged():
    documents = [
        {"key": "/works/OL1W"},
        {"key": "/works/OL2W", "authors": []},
        {"key": "/works/OL3W", "authors": None},
    ]

    for document in documents:
        original = document.copy()
        assert cleanup.clean_work_authors(document) is False
        assert document == original


def test_candidate_query_uses_latest_revision_and_optional_key_filter():
    oldb = MagicMock()
    expected = [SimpleNamespace(id=12, key="/works/OL12W")]
    oldb.query.return_value = expected

    result = cleanup.find_candidate_batch(
        oldb,
        last_id=10,
        batch_size=20,
        keys=["/works/OL12W"],
    )

    assert result == expected
    query = oldb.query.call_args.args[0]
    params = oldb.query.call_args.kwargs["vars"]

    assert "d.revision = t.latest_revision" in query
    assert "jsonb_array_elements" in query
    assert "t.key IN $keys" in query
    assert "t.id > $last_id" in query
    assert params == {
        "last_id": 10,
        "batch_size": 20,
        "keys": ["/works/OL12W"],
    }


def test_fetch_current_documents_reads_raw_latest_revision():
    oldb = MagicMock()
    document = {
        "key": "/works/OL1W",
        "type": {"key": "/type/work"},
        "authors": [malformed_entry()],
    }
    oldb.query.return_value = [SimpleNamespace(key="/works/OL1W", data=json.dumps(document))]

    result = cleanup.fetch_current_documents(oldb, ["/works/OL1W"])

    assert result == [document]
    query = oldb.query.call_args.args[0]
    assert "d.revision = t.latest_revision" in query
    assert "t.key IN $keys" in query


def test_fetch_current_documents_rejects_invalid_work_type():
    oldb = MagicMock()
    document = {"key": "/works/OL1W", "type": None}
    oldb.query.return_value = [SimpleNamespace(key="/works/OL1W", data=json.dumps(document))]

    with pytest.raises(ValueError, match="Expected a work document"):
        cleanup.fetch_current_documents(oldb, ["/works/OL1W"])


def test_dry_run_never_saves_documents():
    candidate = SimpleNamespace(id=12, key="/works/OL12W")
    document = {
        "key": "/works/OL12W",
        "authors": [malformed_entry()],
    }

    with (
        patch.object(cleanup.db, "get_db", return_value=MagicMock()),
        patch.object(cleanup, "find_candidate_batch", side_effect=[[candidate], []]),
        patch.object(cleanup, "fetch_current_documents", return_value=[document]),
        patch.object(cleanup, "save_documents") as save,
        patch.object(cleanup, "was_shutdown_requested", return_value=False),
    ):
        summary = cleanup.run_cleanup(batch_size=10)

    save.assert_not_called()
    assert summary["would_update"] == 1
    assert summary["updated"] == 0


def test_apply_saves_only_documents_that_still_need_cleanup():
    candidate = SimpleNamespace(id=12, key="/works/OL12W")
    document = {
        "key": "/works/OL12W",
        "authors": [malformed_entry()],
    }

    with (
        patch.object(cleanup.db, "get_db", return_value=MagicMock()),
        patch.object(cleanup, "find_candidate_batch", side_effect=[[candidate], []]),
        patch.object(cleanup, "fetch_current_documents", return_value=[document]),
        patch.object(cleanup, "save_documents") as save,
        patch.object(cleanup, "was_shutdown_requested", return_value=False),
    ):
        summary = cleanup.run_cleanup(apply=True, batch_size=10)

    save.assert_called_once()
    assert save.call_args.args[0][0]["key"] == "/works/OL12W"
    assert summary["updated"] == 1


def test_save_documents_uses_import_bot_and_bulk_save():
    document = {"key": "/works/OL1W"}
    site_instance = MagicMock()
    site_instance.save_many.return_value = [{"key": "/works/OL1W", "revision": 2}]

    site_context = MagicMock()
    site_context.get.return_value = site_instance

    with (
        patch.object(cleanup, "site", site_context),
        patch.object(cleanup, "RunAs") as run_as,
    ):
        cleanup.save_documents([document])

    site_context.get.assert_called_once_with()

    run_as.assert_called_once_with("ImportBot")
    site_instance.save_many.assert_called_once_with(
        [document],
        comment=cleanup.COMMENT,
        action=cleanup.ACTION,
    )


def test_parser_defaults_to_dry_run():
    args = cleanup.build_parser().parse_args([])
    assert args.apply is False
    assert args.batch_size == cleanup.DEFAULT_BATCH_SIZE
