import asyncio
import datetime as dt
import os
import sys
from unittest.mock import MagicMock

import pytest

# TODO: Can we remove _init_path someday :(
sys.modules["_init_path"] = MagicMock()

from scripts.solr_updater import solr_updater, transaction_log
from scripts.solr_updater.solr_updater import parse_log
from scripts.solr_updater.transaction_log import TransactionLog, TransactionsOffset, find_removed_keys


class TestParseLog:
    def test_action_save(self):
        sample_record = {
            "action": "save",
            "site": "openlibrary.org",
            "timestamp": "2022-04-07T23:03:33.942746",
            "data": {
                "comment": "Fixed author redirect",
                "key": "/books/OL34239002M",
                "query": {
                    "type": "/type/edition",
                    "authors": ["/authors/OL9388A"],
                    "languages": ["/languages/eng"],
                    "title": "Romeo and Juliet Annotated",
                    "works": ["/works/OL362427W"],
                    "key": "/books/OL34239002M",
                },
                "result": {"key": "/books/OL34239002M", "revision": 3},
                "changeset": {
                    "kind": "update",
                    "author": {"key": "/people/bluebar"},
                    "ip": "123.123.123.123",
                    "comment": "Fixed author redirect",
                    "timestamp": "2022-04-07T23:03:33.942746",
                    "bot": True,
                    "changes": [{"key": "/books/OL34239002M", "revision": 3}],
                    "data": {},
                    "id": "123456",
                    "docs": [
                        {
                            "type": {"key": "/type/edition"},
                            "authors": [{"key": "/authors/OL9388A"}],
                            "languages": [{"key": "/languages/eng"}],
                            "title": "Romeo and Juliet Annotated",
                            "works": [{"key": "/works/OL362427W"}],
                            "key": "/books/OL34239002M",
                            "latest_revision": 3,
                            "revision": 3,
                            "created": {
                                "type": "/type/datetime",
                                "value": "2021-10-01T12:56:46.152576",
                            },
                            "last_modified": {
                                "type": "/type/datetime",
                                "value": "2022-04-07T23:03:33.942746",
                            },
                        }
                    ],
                    "old_docs": [
                        {
                            "type": {"key": "/type/edition"},
                            "authors": [{"key": "/authors/OL9352911A"}],
                            "languages": [{"key": "/languages/eng"}],
                            "title": "Romeo and Juliet Annotated",
                            "works": [{"key": "/works/OL362427W"}],
                            "key": "/books/OL34239002M",
                            "latest_revision": 2,
                            "revision": 2,
                            "created": {
                                "type": "/type/datetime",
                                "value": "2021-10-01T12:56:46.152576",
                            },
                            "last_modified": {
                                "type": "/type/datetime",
                                "value": "2022-02-17T20:17:11.381695",
                            },
                        }
                    ],
                },
                "ip": "123.123.123.123",
                "author": "/people/bluebar",
            },
        }

        assert list(parse_log([sample_record])) == [
            "/books/OL34239002M",
            "/authors/OL9352911A",
        ]

    def test_move_edition(self):
        sample_record = {
            "action": "save_many",
            "site": "openlibrary.org",
            "timestamp": "2022-04-07T23:03:33.942746",
            "data": {
                "comment": "FMove edition",
                "key": "/books/OL34239002M",
                "query": {
                    "type": "/type/edition",
                    "authors": ["/authors/OL9388A"],
                    "languages": ["/languages/eng"],
                    "title": "Romeo and Juliet Annotated",
                    "works": ["/works/OL362427W"],
                    "key": "/books/OL34239002M",
                },
                "result": {"key": "/books/OL34239002M", "revision": 3},
                "changeset": {
                    "kind": "update",
                    "author": {"key": "/people/bluebar"},
                    "ip": "123.123.123.123",
                    "comment": "FMove edition",
                    "timestamp": "2022-04-07T23:03:33.942746",
                    "bot": False,
                    "changes": [{"key": "/books/OL34239002M", "revision": 3}],
                    "data": {},
                    "id": "123456",
                    "docs": [
                        {
                            "type": {"key": "/type/edition"},
                            "authors": [{"key": "/authors/OL9388A"}],
                            "languages": [{"key": "/languages/eng"}],
                            "title": "Romeo and Juliet Annotated",
                            "works": [{"key": "/works/OL42W"}],
                            "key": "/books/OL34239002M",
                            "latest_revision": 3,
                            "revision": 3,
                            "created": {
                                "type": "/type/datetime",
                                "value": "2021-10-01T12:56:46.152576",
                            },
                            "last_modified": {
                                "type": "/type/datetime",
                                "value": "2022-04-07T23:03:33.942746",
                            },
                        }
                    ],
                    "old_docs": [
                        {
                            "type": {"key": "/type/edition"},
                            "authors": [{"key": "/authors/OL9388A"}],
                            "languages": [{"key": "/languages/eng"}],
                            "title": "Romeo and Juliet Annotated",
                            "works": [{"key": "/works/OL362427W"}],
                            "key": "/books/OL34239002M",
                            "latest_revision": 2,
                            "revision": 2,
                            "created": {
                                "type": "/type/datetime",
                                "value": "2021-10-01T12:56:46.152576",
                            },
                            "last_modified": {
                                "type": "/type/datetime",
                                "value": "2022-02-17T20:17:11.381695",
                            },
                        }
                    ],
                },
                "ip": "123.123.123.123",
                "author": "/people/bluebar",
            },
        }

        assert list(parse_log([sample_record])) == [
            "/books/OL34239002M",
            "/works/OL362427W",
        ]

    def test_new_account(self):
        sample_record = {
            "action": "save_many",
            "site": "openlibrary.org",
            "timestamp": "2022-03-29T00:00:07.835173",
            "data": {
                "comment": "Created new account.",
                "query": [
                    {
                        "key": "/people/foobar",
                        "type": {"key": "/type/user"},
                        "displayname": "foobar",
                        "permission": {"key": "/people/foobar/permission"},
                    },
                    {
                        "key": "/people/foobar/usergroup",
                        "type": {"key": "/type/usergroup"},
                        "members": [{"key": "/people/foobar"}],
                    },
                    {
                        "key": "/people/foobar/permission",
                        "type": {"key": "/type/permission"},
                        "readers": [{"key": "/usergroup/everyone"}],
                        "writers": [{"key": "/people/foobar/usergroup"}],
                        "admins": [{"key": "/people/foobar/usergroup"}],
                    },
                ],
                "result": [
                    {"key": "/people/foobar", "revision": 1},
                    {"key": "/people/foobar/usergroup", "revision": 1},
                    {"key": "/people/foobar/permission", "revision": 1},
                ],
                "changeset": {
                    "kind": "new-account",
                    "author": {"key": "/people/foobar"},
                    "ip": "123.123.123.123",
                    "comment": "Created new account.",
                    "timestamp": "2022-03-29T00:00:07.835173",
                    "bot": False,
                    "changes": [
                        {"key": "/people/foobar", "revision": 1},
                        {"key": "/people/foobar/usergroup", "revision": 1},
                        {"key": "/people/foobar/permission", "revision": 1},
                    ],
                    "data": {},
                    "id": "123456",
                    "docs": [
                        {
                            "key": "/people/foobar",
                            "type": {"key": "/type/user"},
                            "displayname": "foobar",
                            "permission": {"key": "/people/foobar/permission"},
                            "latest_revision": 1,
                            "revision": 1,
                            "created": {
                                "type": "/type/datetime",
                                "value": "2022-03-29T00:00:07.835173",
                            },
                            "last_modified": {
                                "type": "/type/datetime",
                                "value": "2022-03-29T00:00:07.835173",
                            },
                        },
                        {
                            "key": "/people/foobar/usergroup",
                            "type": {"key": "/type/usergroup"},
                            "members": [{"key": "/people/foobar"}],
                            "latest_revision": 1,
                            "revision": 1,
                            "created": {
                                "type": "/type/datetime",
                                "value": "2022-03-29T00:00:07.835173",
                            },
                            "last_modified": {
                                "type": "/type/datetime",
                                "value": "2022-03-29T00:00:07.835173",
                            },
                        },
                        {
                            "key": "/people/foobar/permission",
                            "type": {"key": "/type/permission"},
                            "readers": [{"key": "/usergroup/everyone"}],
                            "writers": [{"key": "/people/foobar/usergroup"}],
                            "admins": [{"key": "/people/foobar/usergroup"}],
                            "latest_revision": 1,
                            "revision": 1,
                            "created": {
                                "type": "/type/datetime",
                                "value": "2022-03-29T00:00:07.835173",
                            },
                            "last_modified": {
                                "type": "/type/datetime",
                                "value": "2022-03-29T00:00:07.835173",
                            },
                        },
                    ],
                    "old_docs": [None, None, None],
                },
                "ip": "123.123.123.123",
                "author": "/people/foobar",
            },
        }

        assert list(parse_log([sample_record])) == [
            "/people/foobar",
            "/people/foobar/usergroup",
            "/people/foobar/permission",
        ]

    def test_store_put_force_update(self):
        sample_record = {
            "action": "store.put",
            "site": "openlibrary.org",
            "timestamp": "2022-04-07T23:03:33.942746",
            "data": {
                "key": "solr-force-update",
                "data": {
                    "_key": "solr-force-update",
                    "keys": ["/books/OL1M", "/works/OL1W"],
                    "_rev": None,
                },
            },
        }
        assert list(parse_log([sample_record])) == ["/books/OL1M", "/works/OL1W"]


class TestFindTransactionsStart:
    def write(self, tmp_path, name, content, old=False):
        (tmp_path / name).write_text(content)
        if old:
            os.utime(tmp_path / name, (1, 1))

    def start(self, tmp_path, initial_state=None):
        return solr_updater.find_transactions_start(tmp_path / "solr.transactions-offset.json", tmp_path / "solr.offset", initial_state)

    def test_resumes_from_its_own_offset(self, tmp_path):
        self.write(tmp_path, "solr.offset", "2026-11-03:0", old=True)
        self.write(tmp_path, "solr.transactions-offset.json", '{"transaction": 1234, "force_update": 7}')
        assert self.start(tmp_path) == TransactionsOffset(transaction=1234, force_update=7)

    def test_switching_from_infobase_replays_its_day(self, tmp_path):
        self.write(tmp_path, "solr.transactions-offset.json", '{"transaction": 1234, "force_update": 7}', old=True)
        self.write(tmp_path, "solr.offset", "2026-11-03:4284441")
        assert self.start(tmp_path) == dt.datetime(2026, 11, 3)

    def test_initial_state_when_nothing_saved(self, tmp_path):
        assert self.start(tmp_path, "2026-11-02T08:00") == dt.datetime(2026, 11, 2, 8)

    def test_defaults_to_the_beginning_of_today(self, tmp_path):
        assert self.start(tmp_path) == dt.datetime.combine(dt.datetime.now(dt.UTC).date(), dt.time())


def test_switching_back_to_infobase_log_replays_transactions_day(tmp_path, monkeypatch):
    log_offset_file = tmp_path / "solr.offset"
    transactions_offset_file = tmp_path / "solr.transactions-offset.json"
    log_offset_file.write_text("2026-11-02:4284441")
    os.utime(log_offset_file, (1, 1))
    transactions_offset_file.write_text('{"transaction": 1234, "force_update": 7}')

    async def get_transaction_created_at(transaction_id):
        assert transaction_id == 1234
        return dt.datetime(2026, 11, 3, 18, 45)

    class Seeked(Exception):
        pass

    class FakeInfobaseLog:
        def __init__(self, hostname, exclude=None):
            pass

        def seek(self, offset):
            raise Seeked(offset)

    monkeypatch.setattr(solr_updater, "get_transaction_created_at", get_transaction_created_at)
    monkeypatch.setattr(solr_updater, "InfobaseLog", FakeInfobaseLog)

    with pytest.raises(Seeked) as seeked:
        asyncio.run(solr_updater.run_from_infobase_log(str(log_offset_file), None, None))

    assert seeked.value.args == ("2026-11-03:0",)
    assert log_offset_file.read_text() == "2026-11-03:0"


class TestFindReadThrough:
    def transaction_rows(self, ids: list[int]) -> list[dict]:
        return [
            {
                "xmin": 1,
                "xmax": 5,
                "id": tx_id,
                "created": dt.datetime(2026, 11, 3, 12, tx_id),
                "action": "update",
                "author": None,
                "ip": None,
                "comment": None,
                "changed_key": f"/works/OL{tx_id}W",
                "current_data": None,
                "previous_data": None,
            }
            for tx_id in ids
        ]

    def test_caught_up_is_the_time_of_the_read(self, monkeypatch):
        async def fetch_all(query, params):
            return self.transaction_rows([1, 2])

        monkeypatch.setattr(transaction_log.async_db, "fetch_all", fetch_all)
        log = TransactionLog(0, batch_size=100)
        before = dt.datetime.now(dt.UTC)
        asyncio.run(log.read())
        assert before <= asyncio.run(log.find_read_through()) <= dt.datetime.now(dt.UTC)

    def test_behind_is_when_the_offset_transaction_was_created(self, monkeypatch):
        async def fetch_all(query, params):
            return self.transaction_rows([1, 3])

        async def get_transaction_created_at(offset):
            assert offset == 1
            return dt.datetime(2026, 11, 3, 12, 1)

        monkeypatch.setattr(transaction_log.async_db, "fetch_all", fetch_all)
        monkeypatch.setattr(transaction_log, "get_transaction_created_at", get_transaction_created_at)
        # Waiting on transaction 2, which hasn't committed yet.
        log = TransactionLog(0, batch_size=100)
        asyncio.run(log.read())
        assert asyncio.run(log.find_read_through()) == dt.datetime(2026, 11, 3, 12, 1, tzinfo=dt.UTC)


def test_backlog_trend_needs_five_minutes_and_forgets_after_fifteen():
    trend = solr_updater.BacklogTrend()
    start = dt.datetime(2026, 12, 10, tzinfo=dt.UTC)

    assert trend.add(start, 1000) is None
    assert trend.add(start + dt.timedelta(minutes=4), 900) is None
    assert trend.add(start + dt.timedelta(minutes=10), 400) == 1
    # The start sample is past the window; the 4-minute one, 900 left, is the oldest now.
    assert trend.add(start + dt.timedelta(minutes=18), 1740) == -1


def test_removed_keys_are_the_ones_an_edition_left():
    before = {"key": "/books/OL1M", "type": {"key": "/type/edition"}, "works": [{"key": "/works/OL1W"}]}

    assert find_removed_keys(before, {**before, "works": [{"key": "/works/OL2W"}]}) == {"/works/OL1W"}


def test_a_list_losing_its_seeds_removes_no_keys():
    before = {"key": "/people/a/lists/OL1L", "type": {"key": "/type/list"}, "seeds": [{"key": "/works/OL1W"}, {"key": "/works/OL2W"}]}

    assert find_removed_keys(before, {"key": before["key"], "type": {"key": "/type/delete"}}) == set()
