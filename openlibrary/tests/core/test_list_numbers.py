"""Integration tests for the list and series counts in openlibrary/admin/numbers.py, on a real postgres."""

import json
from datetime import datetime
from types import SimpleNamespace

import pytest
import web

from openlibrary.admin import numbers
from openlibrary.utils.request_context import site as site_context

# The parts of infobase's tables the counts read; infobase creates them itself, so they aren't in openlibrary/core/schema.sql.
TABLES = """
    CREATE TABLE thing (id int PRIMARY KEY, key text UNIQUE, type int, latest_revision int, created timestamp);
    CREATE TABLE transaction (id int PRIMARY KEY, action text, author_id int, created timestamp, changes text);
    CREATE TABLE version (thing_id int, revision int, transaction_id int);
    CREATE TABLE data (thing_id int, revision int, data text);
    CREATE TABLE property (id int, type int, name text);
    CREATE TABLE work_ref (thing_id int, key_id int, value int, ordering int);
    INSERT INTO thing (id, key) VALUES (1, '/type/list'), (2, '/type/series'), (3, '/type/work');
    INSERT INTO property VALUES (5, 3, 'series.series');
"""
START, NOW = datetime(2026, 10, 15), datetime(2026, 10, 15, 12)


@pytest.mark.integration
@pytest.mark.usefixtures("pg_db")
class TestListNumbersIntegration:
    @pytest.fixture
    def db(self, pg_db, monkeypatch):
        db = web.database(**web.config.db_parameters)
        db.printing = False
        db.query(TABLES)
        monkeypatch.setattr(numbers, "cached_bot_accounts", [99])
        monkeypatch.setattr(numbers, "_cached_list_saves", {})
        token = site_context.set(SimpleNamespace(store={}))
        yield db
        site_context.reset(token)
        db.ctx.db.close()

    def save(self, db, tx, thing_id, key, revision, when, doc, author=7):
        if revision == 1:
            db.insert("thing", seqname=False, id=thing_id, key=key, type={"/type/list": 1, "/type/series": 2}.get(doc["type"]["key"], 3), created=when)
        changes = json.dumps([{"key": key, "revision": revision}])
        db.insert("transaction", seqname=False, id=tx, author_id=author, created=when, changes=changes)
        db.insert("version", seqname=False, thing_id=thing_id, revision=revision, transaction_id=tx)
        db.insert("data", seqname=False, thing_id=thing_id, revision=revision, data=json.dumps(doc))

    def run(self, fn, db):
        return fn(thingdb=db, start=START, end=NOW)

    def lst(self, *seeds):
        return {"type": {"key": "/type/list"}, "name": "a\x00b", "seeds": list(seeds)}

    def test_list_activity_editors_and_most_active(self, db):
        key, when = "/people/a/lists/OL1L", datetime(2026, 10, 15, 9)
        self.save(db, 1, 10, key, 1, when, self.lst("subject:a"))
        self.save(db, 2, 10, key, 2, when, self.lst("subject:a", {"key": "/books/OL1M"}))
        self.save(db, 3, 11, "/lists/OL2L", 1, datetime(2026, 10, 1), self.lst(), author=8)
        self.save(db, 4, 12, "/lists/OL3L", 1, when, self.lst(), author=99)
        assert self.run(numbers.admin_range__list_activity, db) == {"created": 1, "deleted": 0, "added": {"subject": 1, "edition": 1}, "removed": {}, "people": 1}
        assert self.run(numbers.admin_range__list_editors_7d, db) == 1
        assert self.run(numbers.admin_range__list_editors_28d, db) == 2
        assert self.run(numbers.admin_range__most_active_lists, db) == [[key, 2], ["/lists/OL2L", 1]]

    def test_growth_is_judged_as_of_a_week_after_the_list_was_made(self, db):
        self.save(db, 1, 10, "/lists/OL1L", 1, datetime(2026, 10, 7, 9), self.lst("subject:a"))
        self.save(db, 2, 10, "/lists/OL1L", 2, datetime(2026, 10, 9), self.lst("subject:a", "subject:b"))
        # Too late to count
        self.save(db, 3, 10, "/lists/OL1L", 3, datetime(2026, 10, 15, 9), self.lst(*[f"subject:{n}" for n in range(9)]))
        self.save(db, 4, 11, "/lists/OL2L", 1, datetime(2026, 10, 7, 9), self.lst("subject:a"))
        assert self.run(numbers.admin_range__list_growth, db) == {"created": 2, "two": 1, "five": 0}

    def test_series_activity_and_sizes(self, db):
        when = datetime(2026, 10, 15, 9)
        work = {"type": {"key": "/type/work"}}
        self.save(db, 1, 10, "/series/OL1L", 1, when, {"type": {"key": "/type/series"}})
        self.save(db, 2, 11, "/works/OL1W", 1, datetime(2026, 10, 1), work)
        self.save(db, 3, 11, "/works/OL1W", 2, when, work | {"series": [{"series": {"key": "/series/OL1L"}}]})
        self.save(db, 4, 12, "/series/OL2L", 1, datetime(2026, 10, 1), {"type": {"key": "/type/series"}})
        db.insert("work_ref", seqname=False, thing_id=11, key_id=5, value=10)
        assert self.run(numbers.admin_range__series_activity, db) == {"created": 1, "deleted": 0, "added": 1, "removed": 0, "people": 1}
        sizes = self.run(numbers.admin_range__series_sizes, db)
        assert (sizes["total"], sizes["empty"], sizes["one"], sizes["works"]) == (2, 1, 1, 1)
        assert sizes["largest"] == [["/series/OL1L", 1]]
