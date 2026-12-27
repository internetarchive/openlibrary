import asyncio
import datetime as dt
import sys
from unittest.mock import MagicMock

import pytest

# TODO: Can we remove _init_path someday :(
sys.modules["_init_path"] = MagicMock()

from openlibrary.utils.retry import MaxRetriesExceeded
from scripts.solr_updater import solr_updater, transaction_log
from scripts.solr_updater.transaction_log import TransactionLog, TransactionsOffset, find_removed_keys


class TestFindTransactionsStart:
    def start(self, tmp_path, initial_state=None):
        return solr_updater.find_transactions_start(tmp_path / "solr.transactions-offset.json", initial_state)

    def test_resumes_from_the_saved_offset(self, tmp_path):
        (tmp_path / "solr.transactions-offset.json").write_text('{"transaction": 1234, "force_update": 7}')
        assert self.start(tmp_path, "2026-11-02") == TransactionsOffset(transaction=1234, force_update=7)

    @pytest.mark.parametrize(
        ("written", "expected"),
        [("2026-11-03:0\n", dt.datetime(2026, 11, 3)), ("2026-11-03", dt.datetime(2026, 11, 3)), ("2026-11-03T10:00", dt.datetime(2026, 11, 3, 10))],
    )
    def test_starts_from_a_point_written_to_the_offset_file(self, tmp_path, written, expected):
        # The Solr reindex steps write e.g. "2026-11-03:0" to solr-next-update.offset before starting solr-next-updater.
        (tmp_path / "solr.transactions-offset.json").write_text(written)
        assert self.start(tmp_path, "2026-11-01") == expected

    def test_initial_state_takes_an_old_infobase_log_offsets_day(self, tmp_path):
        assert self.start(tmp_path, "2026-11-03:4284441") == dt.datetime(2026, 11, 3)

    def test_initial_state_when_nothing_saved(self, tmp_path):
        assert self.start(tmp_path, "2026-11-02T08:00") == dt.datetime(2026, 11, 2, 8)

    def test_defaults_to_the_beginning_of_today(self, tmp_path):
        assert self.start(tmp_path) == dt.datetime.combine(dt.datetime.now(dt.UTC).date(), dt.time())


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


def test_index_batch_retries_same_keys_with_backoff(monkeypatch):
    calls = []
    sleeps = []

    async def fake_update_keys(keys):
        calls.append(keys)
        if len(calls) <= 5:
            raise MaxRetriesExceeded(Exception("Solr unavailable"))
        return len(keys)

    async def record_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(solr_updater, "update_keys", fake_update_keys)
    monkeypatch.setattr(solr_updater.asyncio, "sleep", record_sleep)

    assert asyncio.run(solr_updater.index_batch_with_retry(iter(["/works/OL1W", "/works/OL2W"]))) == 2
    assert calls == [["/works/OL1W", "/works/OL2W"]] * 6
    assert sleeps == [5, 10, 20, 40, 60]


def test_update_keys_requests_solr_failures_to_raise(monkeypatch):
    calls = []
    monkeypatch.setattr(solr_updater, "args", {"ol_url": "http://openlibrary.org", "ol_config": "openlibrary.yml"})
    monkeypatch.setattr(solr_updater.update, "load_configs", lambda *args: None)
    monkeypatch.setattr(solr_updater.update, "can_update_key", lambda key: True)
    monkeypatch.setattr(solr_updater.update, "data_provider", MagicMock(clear_cache=MagicMock()))

    async def fake_update_keys(keys, commit, raise_on_solr_failure):
        calls.append((keys, commit, raise_on_solr_failure))

    monkeypatch.setattr(solr_updater.update, "update_keys", fake_update_keys)

    asyncio.run(solr_updater.update_keys(["/works/OL1W"]))

    assert calls == [(["/works/OL1W"], False, True)]


def test_transaction_batch_retries_before_saving_offset(tmp_path, monkeypatch):
    transactions_offset_file = tmp_path / "solr.transactions-offset.json"
    transactions_offset_file.write_text('{"transaction": 0, "force_update": 0}')
    calls = []
    sleeps = 0

    class StopLoop(Exception):
        pass

    class FakeTransactionLog:
        batch_size = 100
        offset = 10
        missing_ids = frozenset()
        last_created_at = None

        def __init__(self, offset, exclude=None):
            self.read_count = 0

        async def read(self):
            self.read_count += 1
            return ["/works/OL1W"], 1

        async def find_read_through(self):
            return dt.datetime(2026, 12, 9, tzinfo=dt.UTC)

    class FakeForceUpdates:
        last_seq = 0

        def __init__(self, last_seq):
            self.last_seq = last_seq

        async def read(self):
            return []

    async def fake_index_batch(keys):
        calls.append(keys)
        if len(calls) == 1:
            raise MaxRetriesExceeded(Exception("Solr unavailable"))
        assert transactions_offset_file.read_text() == '{"transaction": 0, "force_update": 0}'
        return len(keys)

    async def stop_after_successful_batch(delay):
        nonlocal sleeps
        sleeps += 1
        if sleeps > 1:
            raise StopLoop

    async def fake_latest_transaction_id():
        return 11

    monkeypatch.setattr(solr_updater, "find_transactions_start", lambda *args: TransactionsOffset(transaction=0, force_update=0))
    monkeypatch.setattr(solr_updater, "TransactionLog", FakeTransactionLog)
    monkeypatch.setattr(solr_updater, "ForceUpdates", FakeForceUpdates)
    monkeypatch.setattr(solr_updater, "update_keys", fake_index_batch)
    monkeypatch.setattr(solr_updater.asyncio, "sleep", stop_after_successful_batch)
    monkeypatch.setattr(solr_updater, "get_latest_transaction_id", fake_latest_transaction_id)
    monkeypatch.setattr(solr_updater, "get_solr_next", lambda: True)

    with pytest.raises(StopLoop):
        asyncio.run(solr_updater.run_from_transactions(transactions_offset_file, None, None, "http://openlibrary.org", None))

    assert calls == [["/works/OL1W"], ["/works/OL1W"]]
    assert TransactionsOffset.model_validate_json(transactions_offset_file.read_text()) == TransactionsOffset(
        transaction=10,
        force_update=0,
        indexed_through=dt.datetime(2026, 12, 9, tzinfo=dt.UTC),
        latest_transaction=11,
    )


def test_removed_keys_are_the_ones_an_edition_left():
    before = {"key": "/books/OL1M", "type": {"key": "/type/edition"}, "works": [{"key": "/works/OL1W"}]}

    assert find_removed_keys(before, {**before, "works": [{"key": "/works/OL2W"}]}) == {"/works/OL1W"}


def test_a_list_losing_its_seeds_removes_no_keys():
    before = {"key": "/people/a/lists/OL1L", "type": {"key": "/type/list"}, "seeds": [{"key": "/works/OL1W"}, {"key": "/works/OL2W"}]}

    assert find_removed_keys(before, {"key": before["key"], "type": {"key": "/type/delete"}}) == set()


def test_once_reads_every_waiting_batch_then_exits(tmp_path, monkeypatch):
    transactions_offset_file = tmp_path / "solr.transactions-offset.json"
    transactions_offset_file.write_text('{"transaction": 0, "force_update": 0}')
    indexed = []

    async def fetch_all(query, params):
        ids = range(params["highest_seen_id"] + 1, 151)[: params["limit"]]
        row = {"xmin": 1, "xmax": 1, "created": dt.datetime(2026, 12, 23), "current_data": None, "previous_data": None}
        return [{**row, "id": tx_id, "changed_key": f"/works/OL{tx_id}W"} for tx_id in ids]

    async def fake_update_keys(keys):
        indexed.extend(keys)

    async def fail_on_sleep(delay):
        raise AssertionError("waited for more edits")

    async def no_requests():
        return []

    async def created_at(offset):
        return dt.datetime(2026, 12, 23)

    async def latest_transaction_id():
        return 150

    monkeypatch.setattr(transaction_log.async_db, "fetch_all", fetch_all)
    monkeypatch.setattr(transaction_log, "fetch_force_update_requests", no_requests)
    monkeypatch.setattr(transaction_log, "get_transaction_created_at", created_at)
    monkeypatch.setattr(solr_updater, "get_latest_transaction_id", latest_transaction_id)
    monkeypatch.setattr(solr_updater, "update_keys", fake_update_keys)
    monkeypatch.setattr(solr_updater, "get_solr_next", lambda: True)
    monkeypatch.setattr(solr_updater.asyncio, "sleep", fail_on_sleep)

    asyncio.run(solr_updater.run_from_transactions(transactions_offset_file, None, None, "http://openlibrary.org", None, once=True))

    assert indexed == [f"/works/OL{tx_id}W" for tx_id in range(1, 151)]
    assert TransactionsOffset.model_validate_json(transactions_offset_file.read_text()).transaction == 150
