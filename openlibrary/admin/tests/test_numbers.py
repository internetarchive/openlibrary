import json
import re
from datetime import datetime
from types import SimpleNamespace

import pytest
import web

from openlibrary.admin import numbers
from openlibrary.contribute import book_page, initiatives, save
from openlibrary.utils.request_context import site as site_context


class FakeDB:
    """Records the SQL `numbers` runs and answers every query with one row, or with `rows` when given."""

    def __init__(self, count=7, rows=None):
        self.count = count
        self.rows = rows
        self.queries = []

    def query(self, q, vars=None):
        self.queries.append((q, vars))
        return self.rows if self.rows is not None else [web.storage(count=self.count)]


class FakeStore(dict):
    def get(self, key, default=None):
        return super().get(key, default)


def run(fn, db):
    numbers.cached_bot_accounts = [11, 12]
    try:
        return fn(thingdb=db, coverdb=None, start=datetime(2026, 10, 15), end=datetime(2026, 10, 15, 21, 0, 0))
    finally:
        numbers.cached_bot_accounts = None


def test_edit_counts_split_humans_from_bots():
    for fn, author_clause in [
        (numbers.admin_range__human_edits, "t.author_id NOT IN (11, 12)"),
        (numbers.admin_range__bot_edits, "t.author_id IN (11, 12)"),
    ]:
        db = FakeDB()
        assert run(fn, db) == 7
        [(q, vars)] = db.queries
        sql = str(web.db.reparam(q, vars))
        assert author_clause in sql
        assert "t.action" not in sql
        assert "t.created >= '2026-10-15' and t.created < '2026-10-15 21:00:00'" in sql


def test_catalog_edits_skip_account_creation_and_bots():
    db = FakeDB()
    assert run(numbers.admin_range__catalog_edits, db) == 7
    [(q, vars)] = db.queries
    sql = str(web.db.reparam(q, vars))
    assert "t.action NOT IN ('" in sql
    assert "'new-account'" in sql
    assert "t.author_id NOT IN (11, 12)" in sql
    assert "t.created >= '2026-10-15' and t.created < '2026-10-15 21:00:00'" in sql


def test_book_edits_count_human_changes_to_editions_and_works():
    db = FakeDB()
    assert run(numbers.admin_range__book_edits, db) == 7
    [(q, vars)] = db.queries
    sql = str(web.db.reparam(q, vars))
    assert "t.author_id NOT IN (11, 12)" in sql
    assert "t.changes ~ '\"/(books|works)/OL'" in sql
    assert "t.created >= '2026-10-15' and t.created < '2026-10-15 21:00:00'" in sql


def test_list_edits_count_list_creation_and_seed_edits():
    db = FakeDB()
    assert run(numbers.admin_range__list_edits, db) == 7
    [(q, vars)] = db.queries
    sql = str(web.db.reparam(q, vars))
    assert "t.action IN ('" in sql
    assert "'create-list'" in sql
    assert "'edit-list-seeds'" in sql
    assert "t.created >= '2026-10-15' and t.created < '2026-10-15 21:00:00'" in sql


def test_editor_counts_use_a_rolling_window_ending_at_end():
    for fn, since in [
        (numbers.admin_range__book_editors_7d, "2026-10-08 21:00:00"),
        (numbers.admin_range__book_editors_28d, "2026-09-17 21:00:00"),
    ]:
        db = FakeDB()
        assert run(fn, db) == 7
        [(q, vars)] = db.queries
        sql = str(web.db.reparam(q, vars))
        assert f"t.created >= '{since}' AND t.created < '2026-10-15 21:00:00'" in sql
        assert "t.author_id NOT IN (11, 12)" in sql
        assert "NOT EXISTS" not in sql


def test_editor_counts_without_bots_skip_the_bot_clause():
    db = FakeDB()
    numbers.cached_bot_accounts = []
    try:
        numbers.admin_range__book_editors_28d(thingdb=db, start=datetime(2026, 10, 15), end=datetime(2026, 10, 15, 21, 0, 0))
    finally:
        numbers.cached_bot_accounts = None
    [(q, vars)] = db.queries
    assert "NOT IN" not in str(web.db.reparam(q, vars))


def test_new_editors_have_no_catalog_change_before_the_window():
    db = FakeDB()
    assert run(numbers.admin_range__new_book_editors_28d, db) == 7
    [(q, vars)] = db.queries
    sql = str(web.db.reparam(q, vars))
    assert "NOT EXISTS (SELECT 1 FROM transaction p WHERE p.author_id = e.author_id AND p.created < '2026-09-17 21:00:00'" in sql


def test_tasks_counts_read_the_source_tag():
    for fn in [
        numbers.admin_range__tasks_saves_28d,
        numbers.admin_range__tasks_saves_undone_28d,
        numbers.admin_range__tasks_editors_7d,
        numbers.admin_range__tasks_editors_28d,
    ]:
        db = FakeDB()
        assert run(fn, db) == 7
        [(q, vars)] = db.queries
        assert "key = 'source' AND value = 'contribute'" in str(web.db.reparam(q, vars))


def test_daily_counts_cover_the_calendar_day_not_the_last_24_hours():
    for fn in [
        numbers.admin_range__book_editors_1d,
        numbers.admin_range__new_book_editors_1d,
        numbers.admin_range__tasks_editors_1d,
        numbers.admin_range__tasks_saves_1d,
    ]:
        db = FakeDB()
        assert run(fn, db) == 7
        [(q, vars)] = db.queries
        sql = str(web.db.reparam(q, vars)).lower()
        assert "t.created >= '2026-10-15' and t.created < '2026-10-15 21:00:00'" in sql
        assert "2026-10-14" not in sql


def test_daily_new_editors_have_no_catalog_change_before_that_day():
    db = FakeDB()
    run(numbers.admin_range__new_book_editors_1d, db)
    [(q, vars)] = db.queries
    assert "p.created < '2026-10-15'" in str(web.db.reparam(q, vars))


def test_saves_by_field_is_a_dict_of_the_days_saves():
    db = FakeDB(rows=[web.storage(field="number_of_pages", count=7), web.storage(field="covers", count=2), web.storage(field=None, count=1)])
    assert run(numbers.admin_range__tasks_saves_by_field_1d, db) == {"number_of_pages": 7, "covers": 2}
    [(q, vars)] = db.queries
    sql = str(web.db.reparam(q, vars))
    assert "key = 'source' AND value = 'contribute'" in sql
    assert "t.created >= '2026-10-15' AND t.created < '2026-10-15 21:00:00'" in sql


FROZEN = {"frozen_at": "2026-10-28T12:00:00+00:00", "editions": [["/books/OL1M", 9], ["/books/OL2M", 8]]}


@pytest.fixture
def fake_initiatives(monkeypatch):
    """A stand-in for `openlibrary.contribute.initiatives` with two initiatives, only the first frozen, plus a current site holding its store doc."""
    calls = []

    def gaps_for(picks, site):
        calls.append(len(picks))
        return [["/books/OL1M", 9, ["lccn"], []], ["/books/OL2M", 8, [], ["covers"]]]

    def build_gaps(initiative, site):
        raise AssertionError("the stats run must not pick and freeze a list")

    def initiative(slug, fields):
        return SimpleNamespace(slug=slug, store_key=f"contribute-initiative-{slug}", fields=fields, ends_at=None, start=None)

    registry = [initiative("most-read-test", ("covers", "publishers")), initiative("genres-test", ("genres",))]
    initiatives = SimpleNamespace(
        registry=registry,
        read_definitions=lambda site: [],
        started=lambda definitions: registry,
        gaps_for=gaps_for,
        build_gaps=build_gaps,
        progress=lambda gaps, fields, start: {"open": 1, "done": 1, "not_found": 1, "total": 2, "percent": 91},
        calls=calls,
    )
    monkeypatch.setattr(numbers, "_initiative", lambda: initiatives)
    monkeypatch.setattr(web.ctx, "site", SimpleNamespace(store=FakeStore({"contribute-initiative-most-read-test": FROZEN})), raising=False)
    site_context.set(web.ctx.site)
    return initiatives


def today_kargs(db=None):
    now = datetime.now()
    return {"thingdb": db or FakeDB(), "start": now.replace(hour=0, minute=0, second=0, microsecond=0), "end": now}


def test_initiatives_counts_each_frozen_list_and_skips_the_rest(fake_initiatives):
    assert numbers.admin_range__initiatives(**today_kargs()) == {
        "most-read-test": {"open": 1, "done": 1, "not_found": 1, "editions": 2, "percent": 91, "people": 7}
    }
    assert fake_initiatives.calls == [2]


def test_a_newly_frozen_initiative_is_counted_on_the_next_run(fake_initiatives):
    site_context.get().store["contribute-initiative-genres-test"] = FROZEN
    assert set(numbers.admin_range__initiatives(**today_kargs())) == {"most-read-test", "genres-test"}


def test_initiatives_survive_a_run_that_crosses_midnight(fake_initiatives):
    "A run started at 23:5x reaches this after midnight; the window, not the clock, says it's today's."
    start = datetime(2026, 10, 29)
    assert "most-read-test" in numbers.admin_range__initiatives(thingdb=FakeDB(), start=start, end=start.replace(hour=23, minute=55))


def test_an_ended_initiative_carries_its_last_snapshot_forward(fake_initiatives):
    ended = fake_initiatives.registry[1]
    ended.ends_at = datetime(2026, 10, 1)
    last = {"open": 3, "done": 40, "not_found": 2, "editions": 50, "percent": 90, "people": 12}
    # Two nights missed: the newest doc within reach still has it.
    web.ctx.site.store["counts-2026-10-27"] = {"initiatives": {"genres-test": last}}
    start = datetime(2026, 10, 30)
    counts = numbers.admin_range__initiatives(thingdb=FakeDB(), start=start, end=start.replace(hour=1))
    assert counts["genres-test"] == last
    # Never recounted: only the live one's list is read.
    assert fake_initiatives.calls == [2]


def test_initiatives_wait_for_the_web_app_to_freeze_a_list(fake_initiatives):
    site_context.get().store.clear()
    with pytest.raises(numbers.NoStats):
        numbers.admin_range__initiatives(**today_kargs())
    assert fake_initiatives.calls == []


def test_initiative_people_count_savers_since_the_freeze_by_tag_or_field(fake_initiatives):
    db = FakeDB()
    start = datetime(2026, 11, 2)
    numbers.admin_range__initiatives(thingdb=db, start=start, end=start.replace(hour=21))
    [(q, vars)] = db.queries
    sql = str(web.db.reparam(q, vars))
    assert "count(DISTINCT t.author_id)" in sql
    assert "t.created >= '2026-10-28T12:00:00+00:00' AND t.created < '2026-11-02 21:00:00'" in sql
    assert "key = 'source' AND value = 'contribute'" in sql
    # A save tagged with an initiative counts only there; an untagged one by its field.
    assert "COALESCE(t.data::json->>'initiative' = 'most-read-test', t.data::json->>'field' IN ('covers', 'publishers'))" in sql


def test_initiatives_refuse_past_days(fake_initiatives):
    "The backfill loop calls every function for every past day; a snapshot has no past to report."
    with pytest.raises(numbers.NoStats):
        numbers.admin_range__initiatives(thingdb=FakeDB(), start=datetime(2026, 10, 15), end=datetime(2026, 10, 16))
    assert fake_initiatives.calls == []


def test_other_fills_are_one_query_for_both_keys(monkeypatch):
    monkeypatch.setattr(numbers, "_cached_other_fills", {})
    db = FakeDB(rows=[web.storage(filled=40, undone=3)])
    assert run(numbers.admin_range__other_fills_28d, db) == 40
    assert run(numbers.admin_range__other_fills_undone_28d, db) == 3
    [(q, vars)] = db.queries
    sql = str(web.db.reparam(q, vars))
    # Outside Tasks, by people, on editions, over the 28 days before `end`
    assert "t.id NOT IN (SELECT tx_id FROM transaction_index WHERE key = 'source' AND value = 'contribute')" in sql
    assert "t.author_id NOT IN (11, 12)" in sql
    assert "LIKE '/books/OL%'" in sql
    assert "t.created >= '2026-09-17 21:00:00' AND t.created < '2026-10-15 21:00:00'" in sql


def test_door_counts_narrow_tasks_saves_by_the_door_they_name():
    for fn, clause in [
        (numbers.admin_range__book_page_saves_1d, "t.data::json->>'door' = 'book-page'"),
        (numbers.admin_range__book_page_saves_28d, "t.data::json->>'door' = 'book-page'"),
        (numbers.admin_range__book_page_saves_undone_28d, "t.data::json->>'door' = 'book-page'"),
        (numbers.admin_range__book_page_editors_7d, "t.data::json->>'door' = 'book-page'"),
        (numbers.admin_range__tasks_page_editors_28d, "t.data::json->>'door' IS NULL"),
    ]:
        db = FakeDB()
        assert run(fn, db) == 7
        [(q, vars)] = db.queries
        sql = str(web.db.reparam(q, vars))
        assert "key = 'source' AND value = 'contribute'" in sql
        assert clause in sql
    db = FakeDB()
    run(numbers.admin_range__tasks_saves_28d, db)
    assert "'door'" not in db.queries[0][0]


def test_book_page_door_matches_what_book_page_saves_write():
    assert f"'{book_page.DOOR}'" in numbers.DOORS["book_page"]


def test_not_found_counts_the_days_marks_by_door_from_one_scan(monkeypatch):
    monkeypatch.setattr(numbers, "_cached_not_found", {})
    monkeypatch.setattr(numbers, "_initiative", lambda: initiatives)
    marks = {
        "/people/a": {"at": "2026-10-15T09:00:00", "door": "book-page"},
        "/people/b": {"at": "2026-10-15T20:59:59"},
        # Outside the day, and from before marks were kept
        "/people/c": {"at": "2026-10-15T21:00:00", "door": "book-page"},
        "/people/d": {"at": "2026-10-14T23:00:00"},
    }
    store = FakeStore({"contribute-notfound-OL1M-lccn": {"type": initiatives.NOT_FOUND_TYPE, "people": [*marks, "/people/e"], "marks": marks}})
    scans = []
    store.values = lambda type, limit: scans.append(type) or [store["contribute-notfound-OL1M-lccn"]]
    monkeypatch.setattr(web.ctx, "site", SimpleNamespace(store=store), raising=False)
    site_context.set(web.ctx.site)
    assert run(numbers.admin_range__book_page_not_found_1d, FakeDB()) == 1
    assert run(numbers.admin_range__tasks_page_not_found_1d, FakeDB()) == 1
    assert len(scans) == 1


def test_tasks_fields_match_what_the_headline_initiative_offers():
    assert set(numbers.TASKS_FIELDS) == set(initiatives.MOST_READ.fields)


def test_tasks_source_matches_what_tasks_saves_write():
    assert numbers.TASKS_SOURCE == save.SOURCE


def test_book_change_matches_edition_and_work_keys_only():
    pattern = re.compile(numbers.BOOK_CHANGE)
    assert pattern.search('[{"key": "/books/OL1M", "revision": 2}]')
    assert pattern.search('[{"key": "/works/OL1W", "revision": 2}]')
    assert not pattern.search('[{"key": "/authors/OL1A", "revision": 2}]')
    assert not pattern.search('[{"key": "/people/x/lists/OL1L", "revision": 2}]')


@pytest.fixture(autouse=True)
def restore_site_context():
    token = site_context.set(site_context.get(None))
    yield
    site_context.reset(token)


def test_saves_by_initiative_is_a_dict_of_the_days_saves_that_name_one():
    db = FakeDB(rows=[web.storage(initiative="most-read-2026-11", count=9), web.storage(initiative=None, count=4)])
    assert run(numbers.admin_range__tasks_saves_by_initiative_1d, db) == {"most-read-2026-11": 9}
    [(q, vars)] = db.queries
    sql = str(web.db.reparam(q, vars))
    assert "key = 'source' AND value = 'contribute'" in sql
    assert "t.created >= '2026-10-15' AND t.created < '2026-10-15 21:00:00'" in sql


def test_the_28_day_saves_by_initiative_pair_each_count_with_its_undone():
    class TwoQueries(FakeDB):
        def query(self, q, vars=None):
            self.queries.append((q, vars))
            undone = "latest.data" in q
            return [web.storage(initiative="most-read-2026-11", count=2 if undone else 40), web.storage(initiative=None, count=1)]

    db = TwoQueries()
    assert run(numbers.admin_range__tasks_saves_by_initiative_28d, db) == {"most-read-2026-11": {"saves": 40, "undone": 2}}
    assert len(db.queries) == 2


class RecordsDB:
    """Answers the changesets query with `saves` (author, key, revision), and the records query from `records`."""

    def __init__(self, saves, records):
        self.saves, self.records, self.queries = saves, records, []

    def query(self, q, vars=None):
        self.queries.append((q, vars))
        if "FROM transaction" in q:
            return [web.storage(author=a, changes=json.dumps([{"key": k, "revision": r}])) for a, k, r in self.saves]
        return [web.storage(key=k, revision=r, data=json.dumps(d)) for (k, r), d in self.records.items() if k in vars["keys"]]


def doc(type_, **fields):
    return {"type": {"key": type_}, **fields}


def test_list_activity_compares_each_revision_with_the_one_before():
    new, edited, gone, back = (f"/people/u/lists/OL{n}L" for n in range(4))
    records = {
        (new, 1): doc("/type/list", seeds=[{"key": "/books/OL1M"}, "subject:cats"]),
        (edited, 1): doc("/type/list", seeds=[{"key": "/works/OL2W"}, {"key": "/books/OL9M"}]),
        # A note on an item it already had, so only one is added and one removed.
        (edited, 2): doc("/type/list", seeds=[{"thing": {"key": "/works/OL2W"}, "notes": "new"}, {"key": "/authors/OL3A"}]),
        (gone, 1): doc("/type/list", seeds=[{"key": "/books/OL1M"}]),
        (gone, 2): doc("/type/delete"),
        (back, 2): doc("/type/delete"),
        (back, 3): doc("/type/list", seeds=[{"key": "/books/OL1M"}]),
    }
    db = RecordsDB([(1, new, 1), (1, edited, 2), (2, gone, 2), (3, back, 3)], records)
    assert run(numbers.admin_range__list_activity, db) == {
        "created": 1,
        "deleted": 1,
        "added": {"edition": 1, "subject": 1, "author": 1},
        "removed": {"edition": 1},
        "people": 2,
    }


def test_odd_records_are_counted_without_failing():
    key = "/lists/OL1L"
    records = {
        (key, 1): doc("/type/list", seeds=[None, {"thing": None}, {"key": "/works/OL1W"}, "subject:a\x00b"]),
        ("/lists/OL2L", 1): {"type": "/type/list", "seeds": "x"},
        ("/lists/OL3L", 1): doc("/type/list", seeds="x"),
    }
    db = RecordsDB([(1, k, r) for k, r in records], records)
    assert run(numbers.admin_range__list_activity, db)["added"] == {"work": 1, "subject": 1}


def test_records_are_read_in_batches_and_a_huge_day_is_skipped(monkeypatch):
    saves = [(1, f"/lists/OL{n}L", 1) for n in range(450)]
    db = RecordsDB(saves, {(k, r): doc("/type/list") for _a, k, r in saves})
    assert run(numbers.admin_range__list_activity, db)["created"] == 450
    assert len(db.queries) == 4
    monkeypatch.setattr(numbers, "MAX_CHANGED_RECORDS", 449)
    db.queries.clear()
    with pytest.raises(numbers.NoStats):
        run(numbers.admin_range__list_activity, db)
    assert len(db.queries) == 1


def test_list_growth_is_worked_out_once_a_day():
    rows = {"FROM version": [web.storage(data=json.dumps(doc("/type/list", seeds=["subject:a", "subject:b"])))]}

    class GrowthDB(FakeDB):
        def query(self, q, vars=None):
            self.queries.append((q, vars))
            return rows["FROM version"] if "FROM version" in q else [web.storage(id=1, key="/people/u/lists/OL1L"), web.storage(id=2, key="/works/OL1W")]

    db, store = GrowthDB(), FakeStore()
    token = site_context.set(SimpleNamespace(store=store))
    try:
        assert run(numbers.admin_range__list_growth, db) == {"created": 1, "two": 1, "five": 0}
        assert db.queries[0][1] == {"since": "2026-10-07", "before": "2026-10-08"}
        assert db.queries[1][1] == {"ids": [1], "until": "2026-10-15"}
        store["counts-2026-10-15"] = {"list_growth": {}}
        with pytest.raises(numbers.NoStats):
            run(numbers.admin_range__list_growth, db)
    finally:
        site_context.reset(token)


def test_series_activity_ignores_edits_that_leave_series_alone():
    edge = {"series": {"key": "/series/OL1L"}, "position": "1"}
    records = {
        ("/series/OL1L", 1): doc("/type/series"),
        ("/works/OL1W", 1): doc("/type/work"),
        ("/works/OL1W", 2): doc("/type/work", series=[edge]),
        ("/works/OL2W", 1): doc("/type/work", series=[edge]),
        ("/works/OL2W", 2): doc("/type/work"),
        ("/works/OL3W", 1): doc("/type/work", series=[edge], title="a"),
        ("/works/OL3W", 2): doc("/type/work", series=[edge], title="b"),
        ("/works/OL4W", 1): doc("/type/work", series=[edge]),
        ("/works/OL4W", 2): doc("/type/redirect"),
        ("/works/OL5W", 1): doc("/type/work", series=["Old style"]),
        ("/works/OL5W", 2): doc("/type/work", series=[{"series": "/series/OL1L"}]),
    }
    saves = [(1, "/series/OL1L", 1), (1, "/works/OL1W", 2), (2, "/works/OL2W", 2), (3, "/works/OL3W", 2), (4, "/works/OL4W", 2), (5, "/works/OL5W", 2)]
    assert run(numbers.admin_range__series_activity, RecordsDB(saves, records)) == {"created": 1, "deleted": 0, "added": 1, "removed": 1, "people": 2}


def test_list_windows_and_most_active_lists_share_one_query(monkeypatch):
    monkeypatch.setattr(numbers, "_cached_list_saves", {})

    def save(author, created, key):
        return web.storage(author=author, created=created, changes=json.dumps([{"key": key, "revision": 2}]))

    rows = [
        save(1, datetime(2026, 10, 15, 9), "/people/a/lists/OL1L"),
        save(1, datetime(2026, 10, 14, 9), "/people/a/lists/OL1L"),
        save(2, datetime(2026, 9, 25, 9), "/lists/OL2L"),
    ]
    db = FakeDB(rows=rows)
    assert run(numbers.admin_range__list_editors_7d, db) == 1
    assert run(numbers.admin_range__list_editors_28d, db) == 2
    assert run(numbers.admin_range__most_active_lists, db) == [["/people/a/lists/OL1L", 2], ["/lists/OL2L", 1]]
    assert len(db.queries) == 1


def test_snapshots_are_for_today_only():
    for fn in (numbers.admin_range__list_sizes, numbers.admin_range__series_sizes, numbers.admin_range__most_active_lists):
        with pytest.raises(numbers.NoStats):
            fn(thingdb=FakeDB(), start=datetime(2026, 10, 14), end=datetime(2026, 10, 15))


def test_sizes_are_ranged_with_the_middle_one_as_the_median():
    sizes = numbers.summarize_sizes({0: 2, 1: 5, 4: 1, 150: 2})
    assert sizes == {"empty": 2, "one": 5, "to_5": 1, "to_20": 0, "to_100": 0, "over_100": 2, "total": 10, "median": 1}
    assert numbers.summarize_sizes({})["median"] == 0
