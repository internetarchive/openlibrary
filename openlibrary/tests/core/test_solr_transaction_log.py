"""The Solr updater's transaction-table source, against a real Infobase schema.

Writers use their own psycopg connections so tests can hold a transaction open
while the reader polls, the way concurrent Infobase saves do.
"""

import datetime as dt
import json
import time
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
import pytest_asyncio
import web
from pytest_postgresql import factories
from pytest_postgresql.janitor import DatabaseJanitor

from openlibrary.core import async_db
from scripts.solr_updater.transaction_log import ForceUpdates, TransactionLog, find_force_update_seq_at, find_transaction_id_at

_INFOBASE_SCHEMA = Path(__file__).resolve().parents[2] / "core" / "infobase_schema.sql"

infobase_proc = factories.postgresql_proc(port=None, load=[_INFOBASE_SCHEMA])


# Saved before the autouse ``no_sleep`` fixture patches it: the janitor needs a real wait.
_real_sleep = time.sleep


@pytest_asyncio.fixture
async def infobase_db(infobase_proc, monkeypatch):
    """A fresh Infobase database for one test; returns a function that opens a writer connection."""
    monkeypatch.setattr("time.sleep", _real_sleep)
    dbname = f"test_{uuid4().hex[:8]}"
    params = {"user": infobase_proc.user, "host": infobase_proc.host, "port": infobase_proc.port, "password": infobase_proc.password or ""}
    with DatabaseJanitor(dbname=dbname, template_dbname=infobase_proc.template_dbname, **params):
        monkeypatch.setitem(
            web.config,
            "db_parameters",
            {"dbn": "postgres", "db": dbname, "user": params["user"], "pw": params["password"], "host": params["host"], "port": params["port"]},
        )
        with async_db._entries_lock:
            async_db._entries.clear()
        try:
            yield lambda: psycopg.connect(dbname=dbname, **params)
        finally:
            # Close the pool on the test's loop before the janitor drops the database.
            await async_db.close_pool()
            with async_db._entries_lock:
                async_db._entries.clear()


def save(conn, docs: list[dict], created: dt.datetime | None = None, author: str | None = None) -> int:
    """Write docs the way Infobase's SaveImpl does (without committing): thing, transaction, version, data."""
    changes, rows = [], []
    for doc in docs:
        if row := conn.execute("SELECT id, latest_revision FROM thing WHERE key = %s", (doc["key"],)).fetchone():
            thing_id, revision = row[0], row[1] + 1
            conn.execute("UPDATE thing SET latest_revision = %s WHERE id = %s", (revision, thing_id))
        else:
            revision = 1
            thing_id = conn.execute("INSERT INTO thing (key) VALUES (%s) RETURNING id", (doc["key"],)).fetchone()[0]
        changes.append({"key": doc["key"], "revision": revision})
        rows.append((thing_id, revision, doc))
    author_id = None
    if author:
        author_row = conn.execute("SELECT id FROM thing WHERE key = %s", (author,)).fetchone()
        author_id = author_row[0] if author_row else conn.execute("INSERT INTO thing (key) VALUES (%s) RETURNING id", (author,)).fetchone()[0]
    tx_id = conn.execute(
        "INSERT INTO transaction (action, author_id, changes, created) VALUES ('save_many', %s, %s, %s) RETURNING id",
        (author_id, json.dumps(changes), created or dt.datetime.now(dt.UTC).replace(tzinfo=None)),
    ).fetchone()[0]
    for thing_id, revision, doc in rows:
        conn.execute("INSERT INTO version (thing_id, revision, transaction_id) VALUES (%s, %s, %s)", (thing_id, revision, tx_id))
        conn.execute("INSERT INTO data (thing_id, revision, data) VALUES (%s, %s, %s)", (thing_id, revision, json.dumps({**doc, "revision": revision})))
    return tx_id


def commit_save(connect, docs: list[dict], created: dt.datetime | None = None, author: str | None = None) -> int:
    with connect() as conn:
        return save(conn, docs, created, author)


def work(n: int) -> dict:
    return {"key": f"/works/OL{n}W", "type": {"key": "/type/work"}, "title": f"Work {n}"}


async def poll(log: TransactionLog) -> list[str]:
    return (await log.read())[0]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_moved_edition_reindexes_the_work_and_author_it_left(infobase_db):
    edition = {"key": "/books/OL1M", "type": {"key": "/type/edition"}, "works": [{"key": "/works/OL1W"}], "authors": [{"key": "/authors/OL1A"}]}
    commit_save(infobase_db, [edition])
    commit_save(infobase_db, [{**edition, "works": [{"key": "/works/OL2W"}], "authors": [{"key": "/authors/OL1A"}]}])

    log = TransactionLog(0)

    assert await poll(log) == ["/books/OL1M", "/works/OL1W"]
    assert log.offset == 2


@pytest.mark.integration
@pytest.mark.asyncio
async def test_transaction_that_commits_late_is_not_skipped(infobase_db):
    slow = infobase_db()
    slow_id = save(slow, [work(1)])  # gets id 1, not committed yet
    commit_save(infobase_db, [work(2)])
    log = TransactionLog(0)

    assert await poll(log) == ["/works/OL2W"]
    # Later edits and polls neither skip nor block on the open save.
    last_id = commit_save(infobase_db, [work(3)])
    assert await poll(log) == ["/works/OL3W"]
    assert list(log.missing_ids) == [slow_id]
    assert log.offset == 0

    slow.commit()
    slow.close()

    assert await poll(log) == ["/works/OL1W"]
    assert log.offset == last_id


@pytest.mark.integration
@pytest.mark.asyncio
async def test_excluded_edits_are_skipped_but_still_advance_the_offset(infobase_db):
    commit_save(infobase_db, [work(1)], author="/people/SomeBot")
    commit_save(infobase_db, [work(2)], author="/people/SomeBotTwo")
    last_id = commit_save(infobase_db, [{**work(3), "notes": "Mentions /people/SomeBot in passing"}], author="/people/someone")
    log = TransactionLog(0, exclude='"/people/SomeBot"')

    # The quotes match that account's key exactly, not longer keys or free text mentioning it.
    assert await poll(log) == ["/works/OL2W", "/works/OL3W"]
    assert log.offset == last_id


@pytest.mark.integration
@pytest.mark.asyncio
async def test_rolled_back_transaction_does_not_block_the_offset(infobase_db):
    failed = infobase_db()
    save(failed, [work(1)])
    later_id = commit_save(infobase_db, [work(2)])
    log = TransactionLog(0)
    await poll(log)
    failed.rollback()
    failed.close()

    assert await poll(log) == []
    assert log.offset == later_id


@pytest.mark.integration
@pytest.mark.asyncio
async def test_batches_page_through_a_backlog(infobase_db):
    for n in range(1, 6):
        commit_save(infobase_db, [work(n)])
    log = TransactionLog(0, batch_size=2)

    assert [await poll(log) for _ in range(3)] == [["/works/OL1W", "/works/OL2W"], ["/works/OL3W", "/works/OL4W"], ["/works/OL5W"]]
    assert log.offset == 5


@pytest.mark.integration
@pytest.mark.asyncio
async def test_start_from_a_point_in_time(infobase_db):
    commit_save(infobase_db, [work(1)], created=dt.datetime(2026, 11, 2, 23, 59))
    second = commit_save(infobase_db, [work(2)], created=dt.datetime(2026, 11, 3, 0, 1))

    assert await find_transaction_id_at(dt.datetime(2026, 11, 3)) == second - 1
    assert await find_transaction_id_at(dt.datetime(2026, 11, 4)) == second  # nothing yet: start at the end


@pytest.mark.integration
@pytest.mark.asyncio
async def test_start_from_a_point_in_time_includes_a_later_save_with_a_lower_id(infobase_db):
    # A save that began after another can take its transaction id first.
    lower_id = commit_save(infobase_db, [work(1)], created=dt.datetime(2026, 11, 3, 0, 5))
    commit_save(infobase_db, [work(2)], created=dt.datetime(2026, 11, 3, 0, 1))

    assert await find_transaction_id_at(dt.datetime(2026, 11, 3)) == lower_id - 1


def put_force_update_doc(connect, seqs: list[int]) -> None:
    """The solr-force-update store document as /admin/solr leaves it after requests ``seqs``."""
    requests = [{"seq": n, "time": f"2026-11-03T10:0{n}:00", "keys": [f"/works/OL{n}W"]} for n in seqs]
    doc = json.dumps({"type": "solr-force-update", "keys": requests[-1]["keys"], "requests": requests})
    with connect() as conn:
        conn.execute("INSERT INTO store (key, json) VALUES ('solr-force-update', %s) ON CONFLICT (key) DO UPDATE SET json = EXCLUDED.json", (doc,))


@pytest.mark.integration
@pytest.mark.asyncio
async def test_force_update_requests_are_each_read_once(infobase_db):
    put_force_update_doc(infobase_db, [1, 2])
    force = ForceUpdates(0)

    assert await force.read() == ["/works/OL1W", "/works/OL2W"]
    assert await force.read() == []
    # A third request overwrites the document; only it is new.
    put_force_update_doc(infobase_db, [1, 2, 3])
    assert await force.read() == ["/works/OL3W"]
    assert await find_force_update_seq_at(dt.datetime(2026, 11, 3, 10, 2, 30)) == 2
