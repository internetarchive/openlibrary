"""Integration tests for the reading log counts in openlibrary/admin/numbers.py, on a real postgres."""

from datetime import datetime
from types import SimpleNamespace

import pytest
import web

from openlibrary.admin import numbers
from openlibrary.utils.request_context import site as site_context

TABLES = """
    CREATE TABLE bookshelves_books (username text, work_id int, bookshelf_id int, created timestamp);
    CREATE TABLE ratings (username text, work_id int, rating int, created timestamp);
"""
START, NOW = datetime(2026, 10, 15), datetime(2026, 10, 15, 12)
TODAY, EARLIER = datetime(2026, 10, 15, 9), datetime(2026, 10, 1)


@pytest.mark.integration
@pytest.mark.usefixtures("pg_db")
class TestReadingLogNumbersIntegration:
    @pytest.fixture
    def db(self, pg_db):
        db = web.database(**web.config.db_parameters)
        db.printing = False
        db.query(TABLES)
        token = site_context.set(SimpleNamespace(store={}))
        yield db
        site_context.reset(token)
        db.ctx.db.close()

    def shelve(self, db, username, work_id, shelf, when):
        db.insert("bookshelves_books", seqname=False, username=username, work_id=work_id, bookshelf_id=shelf, created=when)

    def rate(self, db, username, work_id, rating, when):
        db.insert("ratings", seqname=False, username=username, work_id=work_id, rating=rating, created=when)

    def run(self, fn, db):
        return fn(thingdb=db, start=START, end=NOW)

    def test_activity_counts_the_days_shelvings_ratings_and_people(self, db):
        self.shelve(db, "a", 1, 1, TODAY)
        self.shelve(db, "a", 2, 3, TODAY)
        self.shelve(db, "b", 3, 1, TODAY)
        self.shelve(db, "c", 4, 1, EARLIER)
        # A custom shelf isn't one of the reading log's.
        self.shelve(db, "d", 5, 9, TODAY)
        self.rate(db, "a", 2, 5, TODAY)
        self.rate(db, "e", 2, 3, TODAY)
        self.rate(db, "c", 4, 1, EARLIER)
        assert self.run(numbers.admin_range__readinglog_activity, db) == {
            "shelved": {"want_to_read": 2, "currently_reading": 0, "already_read": 1, "stopped_reading": 0},
            "rated": {"1": 0, "2": 0, "3": 1, "4": 0, "5": 1},
            "people": 3,
        }
        assert self.run(numbers.admin_range__readinglog_people_7d, db) == 3
        assert self.run(numbers.admin_range__readinglog_people_28d, db) == 4

    def test_totals_and_most_shelved(self, db):
        for username in "abc":
            self.shelve(db, username, 1, 1, TODAY)
        self.shelve(db, "a", 2, 1, TODAY)
        self.shelve(db, "a", 3, 3, EARLIER)
        self.shelve(db, "b", 3, 1, datetime(2026, 9, 1))
        self.rate(db, "a", 3, 4, TODAY)
        assert self.run(numbers.admin_range__readinglog_totals, db) == {
            "shelves": {"want_to_read": 5, "currently_reading": 0, "already_read": 1, "stopped_reading": 0},
            "stars": {"1": 0, "2": 0, "3": 0, "4": 1, "5": 0},
            "readers": 3,
            "raters": 1,
        }
        assert self.run(numbers.admin_range__readinglog_top, db) == {
            "want_to_read": [["/works/OL1W", 3], ["/works/OL2W", 1]],
            "already_read": [["/works/OL3W", 1]],
            "rated": [["/works/OL3W", 1]],
        }

    def test_snapshots_are_only_for_today(self, db):
        with pytest.raises(numbers.NoStats):
            numbers.admin_range__readinglog_totals(thingdb=db, start=datetime(2026, 10, 14), end=START)
