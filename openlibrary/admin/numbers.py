"""
List of functions that return various numbers which are stored in the
admin database by the stats module.

All functions prefixed with `admin_range__` will be run for each day and the
result will be stored as the part after it. e.g. the result of
admin_range__foo will be stored under the key `foo`.

All functions prefixed with `admin_total__` will be run for the current
day and the result will be stored as `total_<key>`. e.g. the result of
`admin_total__foo` will be stored under the key `total_foo`.

Functions with names other than the these will not be called from the
main harness. They can be utility functions.

"""

import functools
import json
import logging
import re
from collections import Counter
from datetime import timedelta

from openlibrary.utils.request_context import site

logger = logging.getLogger(__name__)


class InvalidType(TypeError):
    pass


class NoStats(TypeError):
    pass


# Utility functions
def query_single_thing(db, typ, start, end):
    "Query the counts a single type from the things table"
    q1 = "SELECT id as id from thing where key=$typ"
    typ = f"/type/{typ}"
    result = db.query(q1, vars=locals())
    try:
        kid = result[0].id
    except IndexError:
        raise InvalidType(f"No id for type '/type/{typ} in the database")

    q2 = "SELECT count(*) as count FROM thing WHERE type=$type_id AND created >= $start_date AND created < $end_date"
    result = db.query(q2, vars={"type_id": kid, "start_date": start, "end_date": end})

    count = result[0].count
    return count


def single_thing_skeleton(**kargs):
    """Returns number of things of `type` added between `start` and `end`.

    `type` is partially applied for admin__[work, edition, user, author, list].
    """
    try:
        typ = kargs["type"]
        start = kargs["start"].strftime("%Y-%m-%d")
        end = kargs["end"].strftime("%Y-%m-%d %H:%M:%S")
        db = kargs["thingdb"]
    except KeyError as k:
        raise TypeError(f"{k} is a required argument for admin_range__{typ}")
    return query_single_thing(db, typ, start, end)


cached_bot_accounts = None


def get_bot_accounts(thingdb=None) -> list[int]:
    """
    Returns a list of all `thing` table IDs that are associated with
    bot accounts.
    """
    bot_query = """
        SELECT id
        FROM thing
        WHERE key IN (
          SELECT REPLACE(key, 'account/', '/people/')
          FROM store
          WHERE id IN (
            SELECT store_id
            FROM store_index
            WHERE type = 'account'
              AND name = 'bot'
              AND value <> 'false'
          )
        )
    """
    oldb = thingdb
    return [item.get("id") for item in list(oldb.query(bot_query))]


def _get_cached_bot_accounts(thingdb=None) -> list[int]:
    """
    Returns a list of `thing` table IDs that are associated with
    bot accounts.

    Results are cached in the global `cached_bot_accounts`
    variable.  If this variable is not set, the `get_bot_accounts`
    function is used to fetch these identifiers.
    """
    global cached_bot_accounts
    if cached_bot_accounts is None:
        cached_bot_accounts = get_bot_accounts(thingdb=thingdb)
    return cached_bot_accounts


# Public functions that are used by stats.py
def _count_transactions(db, start, end, where="", **vars):
    "Transactions between `start` and `end`, narrowed by `where` (an SQL fragment using `vars`)."
    sql = f"SELECT count(t.id) AS count FROM transaction t WHERE t.created >= $start and t.created < $end{where}"
    return db.query(sql, vars={"start": start, "end": end, **vars})[0].count


def _range_args(fn_name, kargs):
    try:
        return kargs["thingdb"], kargs["start"].strftime("%Y-%m-%d"), kargs["end"].strftime("%Y-%m-%d %H:%M:%S")
    except KeyError as k:
        raise TypeError(f"{k} is a required argument for {fn_name}")


def admin_range__human_edits(**kargs):
    "Transactions by non-bot accounts between `start` and `end`, signups and all. See `admin_range__catalog_edits`."
    db, start, end = _range_args("admin_range__human_edits", kargs)
    bot_ids = _get_cached_bot_accounts(thingdb=db)
    return _count_transactions(db, start, end, " AND t.author_id NOT IN $bot_ids", bot_ids=bot_ids)


def admin_range__bot_edits(**kargs):
    "Transactions by bot accounts between `start` and `end`."
    db, start, end = _range_args("admin_range__bot_edits", kargs)
    bot_ids = _get_cached_bot_accounts(thingdb=db)
    return _count_transactions(db, start, end, " AND t.author_id IN $bot_ids", bot_ids=bot_ids)


# Transactions that aren't edits to the catalog. Every signup writes a `new-account`
# transaction, and at ~10k signups a day they outnumber real edits several times over.
NON_EDIT_ACTIONS = (
    "new-account",
    "register",
    "create-stats",
    "edit-blocked-ips",
    "edit-usergroup-add-member",
    "edit-usergroup-delete-member",
    "bulk-edit-permissions",
)


def admin_range__catalog_edits(**kargs):
    """Human edits that change the catalog: `admin_range__human_edits` without signups and admin
    housekeeping. A separate key so the daily docs written before it existed keep their meaning."""
    db, start, end = _range_args("admin_range__catalog_edits", kargs)
    bot_ids = _get_cached_bot_accounts(thingdb=db)
    return _count_transactions(
        db, start, end, " AND t.action NOT IN $non_edit_actions AND t.author_id NOT IN $bot_ids", bot_ids=bot_ids, non_edit_actions=NON_EDIT_ACTIONS
    )


# Someone making or changing a list; `edit-list-seeds` is a save of what's on it.
LIST_EDIT_ACTIONS = ("create-list", "edit-list-seeds")


def admin_range__list_edits(**kargs):
    "Counts lists created or edited between `start` and `end`."
    db, start, end = _range_args("admin_range__list_edits", kargs)
    return _count_transactions(db, start, end, " AND t.action IN $list_edit_actions", list_edit_actions=LIST_EDIT_ACTIONS)


# A changeset that touches an edition or work record, whatever its action name: the records Tasks edits.
BOOK_CHANGE = '"/(books|works)/OL'
# `data.source` on Tasks saves; matches `openlibrary.contribute.save.SOURCE`. Infogami indexes it in `transaction_index`.
TASKS_SOURCE = "contribute"


def _window_args(fn_name, kargs, days):
    """The `days` before `end`: rolling windows, since distinct editors don't add up across days.

    `days=1` is the calendar day the gatherer hands in as `start`..`end`, like the other daily keys. For today's hourly
    run that is midnight to now; a window ending at `end` would be the last 24 hours instead, and a bar per day would
    double-count the evening before."""
    if days == 1:
        return _range_args(fn_name, kargs)
    try:
        db, end = kargs["thingdb"], kargs["end"]
    except KeyError as k:
        raise TypeError(f"{k} is a required argument for {fn_name}")
    return db, (end - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S")


def _not_bot(db) -> tuple[str, list]:
    "A clause leaving out bot accounts, and their ids. `NOT IN ()` is a syntax error, and a dev database may have no bots."
    bot_ids = _get_cached_bot_accounts(thingdb=db)
    return (" AND t.author_id NOT IN $bot_ids" if bot_ids else ""), bot_ids


def admin_range__book_edits(**kargs):
    "Human edits to edition and work records between `start` and `end`: what the Editing Stats page counts as edits."
    db, start, end = _range_args("admin_range__book_edits", kargs)
    not_bot, bot_ids = _not_bot(db)
    return _count_transactions(db, start, end, f" AND t.author_id IS NOT NULL{not_bot} AND t.changes ~ $book_change", bot_ids=bot_ids, book_change=BOOK_CHANGE)


def _count_editors(db, since, end, where="", **vars):
    "Signed-in, non-bot accounts with a change to an edition or work between `since` and `end`, narrowed by `where`."
    not_bot, bot_ids = _not_bot(db)
    sql = f"""
        WITH editors AS (
            SELECT DISTINCT t.author_id FROM transaction t
            WHERE t.created >= $since AND t.created < $end AND t.author_id IS NOT NULL{not_bot} AND t.changes ~ $book_change
        )
        SELECT count(*) AS count FROM editors e WHERE true{where}
    """
    vars = {"since": since, "end": end, "bot_ids": bot_ids, "book_change": BOOK_CHANGE, **vars}
    return db.query(sql, vars=vars)[0].count


def book_editors(days, **kargs):
    "Accounts that changed an edition or work in the `days` before `end`."
    db, since, end = _window_args(f"admin_range__book_editors_{days}d", kargs, days)
    return _count_editors(db, since, end)


def new_book_editors(days, **kargs):
    "Of `book_editors`, those whose first change ever to an edition or work falls in the window."
    db, since, end = _window_args(f"admin_range__new_book_editors_{days}d", kargs, days)
    earlier = " AND NOT EXISTS (SELECT 1 FROM transaction p WHERE p.author_id = e.author_id AND p.created < $since AND p.changes ~ $book_change)"
    return _count_editors(db, since, end, earlier)


TASKS_SAVES = "SELECT tx_id FROM transaction_index WHERE key = 'source' AND value = $tasks_source"

# Where a Tasks save was made. A save from the book page's drawer names its door (`openlibrary.contribute.book_page.DOOR`);
# one from a Tasks page names none. The `tasks_*` keys count every door.
DOORS = {
    "book_page": " AND t.data::json->>'door' = 'book-page'",
    "tasks_page": " AND t.data::json->>'door' IS NULL",
}


def _count_tasks_editors(db, since, end, door=""):
    where = DOORS[door] if door else ""
    sql = f"SELECT count(DISTINCT t.author_id) AS count FROM transaction t WHERE t.created >= $since AND t.created < $end AND t.id IN ({TASKS_SAVES}){where}"
    return db.query(sql, vars={"since": since, "end": end, "tasks_source": TASKS_SOURCE})[0].count


def tasks_editors(days, door="", **kargs):
    "Accounts that saved a task in the `days` before `end`, from any door or only `door`."
    db, since, end = _window_args(f"admin_range__{door or 'tasks'}_editors_{days}d", kargs, days)
    return _count_tasks_editors(db, since, end, door)


def tasks_saves(days, door="", **kargs):
    "Tasks saves in the `days` before `end`, from any door or only `door`."
    db, since, end = _window_args(f"admin_range__{door or 'tasks'}_saves_{days}d", kargs, days)
    where = f" AND t.id IN ({TASKS_SAVES})" + (DOORS[door] if door else "")
    return _count_transactions(db, since, end, where, tasks_source=TASKS_SOURCE)


# The `_1d` keys are what a bar-per-day chart plots; the 7d and 28d windows stay for the headline numbers, and a
# week or month view samples them at the end of each period.
admin_range__book_editors_1d = functools.partial(book_editors, 1)
admin_range__book_editors_7d = functools.partial(book_editors, 7)
admin_range__book_editors_28d = functools.partial(book_editors, 28)
admin_range__new_book_editors_1d = functools.partial(new_book_editors, 1)
admin_range__new_book_editors_7d = functools.partial(new_book_editors, 7)
admin_range__new_book_editors_28d = functools.partial(new_book_editors, 28)
admin_range__tasks_editors_1d = functools.partial(tasks_editors, 1)
admin_range__tasks_editors_7d = functools.partial(tasks_editors, 7)
admin_range__tasks_editors_28d = functools.partial(tasks_editors, 28)
admin_range__tasks_saves_1d = functools.partial(tasks_saves, 1)
admin_range__tasks_saves_28d = functools.partial(tasks_saves, 28)
# Book-page saves; a Tasks page's own are the `tasks_*` count less these. Editors don't subtract, so each door has its own.
admin_range__book_page_saves_1d = functools.partial(tasks_saves, 1, "book_page")
admin_range__book_page_saves_28d = functools.partial(tasks_saves, 28, "book_page")
admin_range__book_page_editors_1d = functools.partial(tasks_editors, 1, "book_page")
admin_range__book_page_editors_7d = functools.partial(tasks_editors, 7, "book_page")
admin_range__book_page_editors_28d = functools.partial(tasks_editors, 28, "book_page")
admin_range__tasks_page_editors_1d = functools.partial(tasks_editors, 1, "tasks_page")
admin_range__tasks_page_editors_7d = functools.partial(tasks_editors, 7, "tasks_page")
admin_range__tasks_page_editors_28d = functools.partial(tasks_editors, 28, "tasks_page")


def saves_by_field(door="", **kargs):
    "The day's Tasks saves by the field they filled, e.g. `{'number_of_pages': 7, 'covers': 2}`, from any door or only `door`."
    db, start, end = _range_args(f"admin_range__{door or 'tasks'}_saves_by_field_1d", kargs)
    sql = f"""
        SELECT t.data::json->>'field' AS field, count(*) AS count FROM transaction t
        WHERE t.created >= $start AND t.created < $end AND t.id IN ({TASKS_SAVES}){DOORS[door] if door else ""}
        GROUP BY 1
    """
    rows = db.query(sql, vars={"start": start, "end": end, "tasks_source": TASKS_SOURCE})
    return {row.field: row.count for row in rows if row.field}


# Stored as dicts.
admin_range__tasks_saves_by_field_1d = functools.partial(saves_by_field, "")
admin_range__book_page_saves_by_field_1d = functools.partial(saves_by_field, "book_page")


def admin_range__tasks_saves_by_initiative_1d(**kargs):
    """The day's Tasks saves by the initiative they count toward, e.g. `{'most-read-2026-11': 9}`. Stored as a dict.
    A save from before saves named their initiative is left out."""
    db, start, end = _range_args("admin_range__tasks_saves_by_initiative_1d", kargs)
    sql = f"""
        SELECT t.data::json->>'initiative' AS initiative, count(*) AS count FROM transaction t
        WHERE t.created >= $start AND t.created < $end AND t.id IN ({TASKS_SAVES})
        GROUP BY 1
    """
    rows = db.query(sql, vars={"start": start, "end": end, "tasks_source": TASKS_SOURCE})
    return {row.initiative: row.count for row in rows if row.initiative}


# Initiative counts. The frozen edition lists and the not-found marks live in the store, so these read through
# `site.get()`, which `stats.setup_ol_config` provides, rather than through `thingdb`.
def _initiative():
    from openlibrary.contribute import initiatives

    return initiatives


# How far back to look for an ended initiative's last snapshot, so a few nights the job missed don't drop it.
LAST_SNAPSHOT_DAYS = 14


def _last_snapshot(slug: str, before) -> dict | None:
    """The initiative's figures in the newest count doc before ``before``, or None if none in ``LAST_SNAPSHOT_DAYS`` has them."""
    from openlibrary.core.admin import initiative_counts

    for days in range(1, LAST_SNAPSHOT_DAYS + 1):
        if (doc := site.get().store.get((before - timedelta(days=days)).strftime("counts-%Y-%m-%d"))) and (snap := initiative_counts(doc).get(slug)):
            return snap
    return None


def _initiative_people(db, initiative, since: str, end: str) -> int:
    """Accounts that saved for ``initiative`` from ``since`` to ``end``. A save names its initiative; one from before saves did
    is matched by its field, which no two initiatives shared then."""
    sql = f"""
        SELECT count(DISTINCT t.author_id) AS count FROM transaction t
        WHERE t.created >= $since AND t.created < $end AND t.id IN ({TASKS_SAVES})
          AND COALESCE(t.data::json->>'initiative' = $slug, t.data::json->>'field' IN $fields)
    """
    vars = {"since": since, "end": end, "tasks_source": TASKS_SOURCE, "slug": initiative.slug, "fields": list(initiative.fields)}
    return db.query(sql, vars=vars)[0].count


def admin_range__initiatives(**kargs):
    """Every initiative's progress as of now, by slug: details still open, editions done, details nobody could find, editions
    on the list, and people who have saved for it since the list was frozen. Stored as a dict, so an initiative added to the
    registry is counted from the next run, with nothing to set up. Read with `openlibrary.core.admin.initiative_counts`.

    Only for today: a snapshot has no history, and the backfill loop would otherwise stamp today's figures onto every past
    day. An initiative whose list the web app hasn't frozen yet is left out; this never picks one."""
    try:
        start, end = kargs["start"], kargs["end"]
    except KeyError as k:
        raise TypeError(f"{k} is a required argument for admin_range__initiatives")
    # Only the run's first window, which ends at "now", is shorter than a day. Checking the clock instead would
    # skip the snapshot when a run that started before midnight gets here after it.
    if end - start >= timedelta(days=1):
        raise NoStats
    db, _start, end_str = _range_args("admin_range__initiatives", kargs)
    initiatives = _initiative()
    counts = {}
    # Read fresh, not through the web app's cache. One that ended before this day keeps its last snapshot, carried
    # into today's doc so pages reading only the last few days still find its final figures.
    for initiative in initiatives.started(initiatives.read_definitions(site.get())):
        if initiative.ends_at and initiative.ends_at.replace(tzinfo=None) < start:
            if last := _last_snapshot(initiative.slug, start):
                counts[initiative.slug] = last
            continue
        if not (frozen := site.get().store.get(initiative.store_key)):
            continue
        p = initiatives.progress(initiatives.gaps_for(frozen["editions"], site.get()), initiative.fields, initiative.start)
        counts[initiative.slug] = {
            "open": p["open"],
            "done": p["done"],
            "not_found": p["not_found"],
            "editions": p["total"],
            "percent": p["percent"],
            "people": _initiative_people(db, initiative, frozen["frozen_at"], end_str),
        }
    if not counts:
        raise NoStats
    return counts


# Tasks saves from $since to $end whose value the record no longer holds; the caller writes the SELECT list.
TASKS_SAVES_UNDONE = f"""
    FROM transaction t
    JOIN thing th ON th.key = t.changes::json->0->>'key'
    JOIN data saved ON saved.thing_id = th.id AND saved.revision = (t.changes::json->0->>'revision')::int
    JOIN data latest ON latest.thing_id = th.id AND latest.revision = th.latest_revision
    WHERE t.created >= $since AND t.created < $end AND t.id IN ({TASKS_SAVES})
      AND latest.data::jsonb->'type' = saved.data::jsonb->'type'
      AND NOT COALESCE((latest.data::jsonb -> (t.data::json->>'field')) @> (saved.data::jsonb -> (t.data::json->>'field')), false)
"""


def admin_range__tasks_saves_undone_28d(**kargs):
    """Tasks saves in the 28 days before `end` whose value the record no longer holds, by undo, revert or a later edit.

    Checked against the record as it is when this runs. Merged or deleted records are left out.
    """
    db, since, end = _window_args("admin_range__tasks_saves_undone_28d", kargs, 28)
    sql = f"SELECT count(*) AS count {TASKS_SAVES_UNDONE}"
    return db.query(sql, vars={"since": since, "end": end, "tasks_source": TASKS_SOURCE})[0].count


def admin_range__book_page_saves_undone_28d(**kargs):
    "Of `book_page_saves_28d`, the values the record no longer holds, checked like `tasks_saves_undone_28d`."
    db, since, end = _window_args("admin_range__book_page_saves_undone_28d", kargs, 28)
    sql = f"SELECT count(*) AS count {TASKS_SAVES_UNDONE}{DOORS['book_page']}"
    return db.query(sql, vars={"since": since, "end": end, "tasks_source": TASKS_SOURCE})[0].count


def admin_range__tasks_saves_by_initiative_28d(**kargs):
    """Each initiative's Tasks saves in the 28 days before `end`, as `{slug: {"saves": n, "undone": n}}`: how many, and how
    many of those the record no longer holds, counted as `tasks_saves_undone_28d` does. Stored as a dict."""
    db, since, end = _window_args("admin_range__tasks_saves_by_initiative_28d", kargs, 28)
    vars = {"since": since, "end": end, "tasks_source": TASKS_SOURCE}
    saves = f"""
        SELECT t.data::json->>'initiative' AS initiative, count(*) AS count FROM transaction t
        WHERE t.created >= $since AND t.created < $end AND t.id IN ({TASKS_SAVES})
        GROUP BY 1
    """
    undone = f"SELECT t.data::json->>'initiative' AS initiative, count(*) AS count {TASKS_SAVES_UNDONE} GROUP BY 1"
    counts = {row.initiative: {"saves": row.count, "undone": 0} for row in db.query(saves, vars=vars) if row.initiative}
    for row in db.query(undone, vars=vars):
        if row.initiative in counts:
            counts[row.initiative]["undone"] = row.count
    return counts


# The fields the headline initiative offers; matches `openlibrary.contribute.initiatives.MOST_READ.fields`. Only the gatherer's own constants go into the SQL.
TASKS_FIELDS = ("covers", "languages", "number_of_pages", "publishers")
_cached_other_fills: dict[tuple[str, str], dict[str, int]] = {}


def _other_fills(kargs) -> dict[str, int]:
    """The guardrail's baseline: Tasks fields filled from empty on an edition by a person outside Tasks in the 28 days
    before `end`, and how many of those values the record no longer holds. Checked like `tasks_saves_undone_28d`, so the
    two rates compare. One query serves both keys."""
    db, since, end = _window_args("admin_range__other_fills_28d", kargs, 28)
    if (since, end) not in _cached_other_fills:
        bot_ids = _get_cached_bot_accounts(thingdb=db)
        not_bot = " AND t.author_id NOT IN $bot_ids" if bot_ids else ""
        empty = "('null'::jsonb, '\"\"'::jsonb, '[]'::jsonb)"
        fields = ", ".join(f"'{f}'" for f in TASKS_FIELDS)
        sql = f"""
            WITH edits AS (
                SELECT c->>'key' AS key, (c->>'revision')::int AS revision
                FROM transaction t, jsonb_array_elements(t.changes::jsonb) c
                WHERE t.created >= $since AND t.created < $end AND t.author_id IS NOT NULL{not_bot}
                  AND t.changes ~ $edition_change AND t.id NOT IN ({TASKS_SAVES}) AND c->>'key' LIKE $edition_key
            ),
            fills AS (
                SELECT saved.data::jsonb -> f.field AS value, latest.data::jsonb -> f.field AS now
                FROM edits e
                JOIN thing th ON th.key = e.key
                JOIN data saved ON saved.thing_id = th.id AND saved.revision = e.revision
                JOIN data prev ON prev.thing_id = th.id AND prev.revision = e.revision - 1
                JOIN data latest ON latest.thing_id = th.id AND latest.revision = th.latest_revision
                CROSS JOIN unnest(ARRAY[{fields}]) AS f(field)
                WHERE COALESCE(prev.data::jsonb -> f.field, 'null'::jsonb) IN {empty}
                  AND COALESCE(saved.data::jsonb -> f.field, 'null'::jsonb) NOT IN {empty}
                  AND latest.data::jsonb->'type' = saved.data::jsonb->'type'
            )
            SELECT count(*) AS filled, count(*) FILTER (WHERE NOT COALESCE(now @> value, false)) AS undone FROM fills
        """
        vars = {"since": since, "end": end, "bot_ids": bot_ids, "tasks_source": TASKS_SOURCE, "edition_change": '"/books/OL', "edition_key": "/books/OL%"}
        row = db.query(sql, vars=vars)[0]
        _cached_other_fills[(since, end)] = {"filled": row.filled, "undone": row.undone}
    return _cached_other_fills[(since, end)]


_cached_not_found: dict[tuple[str, str], dict[str, int]] = {}


def _not_found_by_door(kargs) -> dict[str, int]:
    """People who said they couldn't find a detail between `start` and `end`, by door. One store scan serves both keys."""
    _db, start, end = _range_args("admin_range__tasks_page_not_found_1d", kargs)
    if (start, end) not in _cached_not_found:
        counts = {"book_page": 0, "tasks_page": 0}
        for doc in site.get().store.values(type=_initiative().NOT_FOUND_TYPE, limit=100_000):
            for mark in (doc.get("marks") or {}).values():
                # `at` is an ISO timestamp, so it compares as text with the window's ends.
                if start <= mark["at"].replace("T", " ") < end:
                    counts["book_page" if mark.get("door") == "book-page" else "tasks_page"] += 1
        _cached_not_found[(start, end)] = counts
    return _cached_not_found[(start, end)]


def admin_range__book_page_not_found_1d(**kargs):
    "The day's \"I couldn't find it\" answers given in the book page's drawer."
    return _not_found_by_door(kargs)["book_page"]


def admin_range__tasks_page_not_found_1d(**kargs):
    "The day's \"I couldn't find it\" answers given on a Tasks page."
    return _not_found_by_door(kargs)["tasks_page"]


def admin_range__other_fills_28d(**kargs):
    "Tasks fields filled from empty outside Tasks, by people, in the 28 days before `end`: the guardrail's baseline."
    return _other_fills(kargs)["filled"]


def admin_range__other_fills_undone_28d(**kargs):
    "Of `other_fills_28d`, the values the record no longer holds, checked like `tasks_saves_undone_28d`."
    return _other_fills(kargs)["undone"]


# A changeset that touches a list. Matched by key, not action: action names have changed over the years, and the edit form
# saves changes to a list's items under `create-list`.
LIST_CHANGE = '"(/people/[^/"]+)?/lists/OL'
LIST_KEY = "^(/people/[^/]+)?/lists/OL[0-9]+L$"
# A changeset that touches a series, or a work, which names the series it's in.
SERIES_CHANGE = '"/(works|series)/OL'
SERIES_KEY = "^/(works|series)/OL[0-9]+[WL]$"

# A day with more changed records than this goes uncounted rather than loading the database: an unusual day is a spam wave
# or a bulk edit.
MAX_CHANGED_RECORDS = 10_000
BATCH_SIZE = 200


def _batches(items: list):
    return (items[i : i + BATCH_SIZE] for i in range(0, len(items), BATCH_SIZE))


def _changed_records(fn_name, kargs, change: str, key_pattern: str) -> list[tuple[int, dict, dict]]:
    """The records with keys matching `key_pattern` that people, not bots, saved between `start` and `end`, as
    `(author id, saved record, the record before)`; the record before is empty for a new one.

    Two steps, so each is an index lookup whatever the planner guesses: the day's changesets by `transaction.created`,
    then the revisions they name, a batch of keys at a time."""
    db, start, end = _range_args(fn_name, kargs)
    not_bot, bot_ids = _not_bot(db)
    sql = f"""
        SELECT t.author_id AS author, t.changes AS changes FROM transaction t
        WHERE t.created >= $start AND t.created < $end AND t.author_id IS NOT NULL{not_bot} AND t.changes ~ $change
        LIMIT $limit
    """
    vars = {"start": start, "end": end, "bot_ids": bot_ids, "change": change, "limit": MAX_CHANGED_RECORDS + 1}
    saves = [
        (row.author, c["key"], c["revision"])
        for row in db.query(sql, vars=vars)
        for c in json.loads(row.changes)
        if re.match(key_pattern, c["key"]) and c["revision"]
    ]
    if len(saves) > MAX_CHANGED_RECORDS:
        logger.warning("  %s - more than %s changed records, not counted", fn_name, MAX_CHANGED_RECORDS)
        raise NoStats

    revisions: dict[tuple[str, int], dict] = {}
    for batch in _batches(saves):
        wanted = {(key, r) for _author, key, revision in batch for r in (revision, revision - 1) if r}
        sql = """
            SELECT th.key AS key, d.revision AS revision, d.data AS data
            FROM thing th JOIN data d ON d.thing_id = th.id
            WHERE th.key IN $keys AND d.revision IN $revisions
        """
        rows = db.query(sql, vars={"keys": sorted({k for k, _r in wanted}), "revisions": sorted({r for _k, r in wanted})})
        revisions |= {(row.key, row.revision): json.loads(row.data) for row in rows if (row.key, row.revision) in wanted}
    return [(author, revisions[key, r], revisions.get((key, r - 1), {})) for author, key, r in saves if (key, r) in revisions]


def _ref(value) -> str | None:
    "The key of a reference, None for anything else: old records hold odd shapes."
    return value.get("key") if isinstance(value, dict) else None


def _items(doc: dict, name: str) -> list:
    value = doc.get(name)
    return value if isinstance(value, list) else []


def _seed_keys(doc: dict) -> set[str]:
    "The keys on a list's record: a subject is a bare string, anything else a reference, inside `thing` if it has notes."
    keys = set()
    for seed in _items(doc, "seeds"):
        if isinstance(seed, str):
            keys.add(seed)
        elif key := _ref(seed) or (_ref(seed.get("thing")) if isinstance(seed, dict) else None):
            keys.add(key)
    return keys


def seed_kind(key: str) -> str:
    "What a list item is, for the stats: `edition`, `work`, `author` or `subject`."
    for prefix, kind in (("/books/", "edition"), ("/works/", "work"), ("/authors/", "author")):
        if key.startswith(prefix):
            return kind
    return "subject"


# How far back the list editor windows and the most active lists look.
LIST_WINDOW_DAYS = 28
MAX_LIST_SAVES = 200_000
MOST_ACTIVE_LISTS = 10
_cached_list_saves: dict[tuple[str, str], list] = {}


def _list_saves(kargs) -> list:
    """The changesets in the `LIST_WINDOW_DAYS` before `end` in which people, not bots, changed a list: `author`, `created`
    and `changes` each. One query serves the editor windows and the most active lists."""
    db, since, end = _window_args("admin_range__list_editors_28d", kargs, LIST_WINDOW_DAYS)
    if (since, end) not in _cached_list_saves:
        not_bot, bot_ids = _not_bot(db)
        sql = f"""
            SELECT t.author_id AS author, t.created AS created, t.changes AS changes FROM transaction t
            WHERE t.created >= $since AND t.created < $end AND t.author_id IS NOT NULL{not_bot} AND t.changes ~ $change
            LIMIT $limit
        """
        vars = {"since": since, "end": end, "bot_ids": bot_ids, "change": LIST_CHANGE, "limit": MAX_LIST_SAVES + 1}
        _cached_list_saves.clear()
        _cached_list_saves[(since, end)] = list(db.query(sql, vars=vars))
    saves = _cached_list_saves[(since, end)]
    if len(saves) > MAX_LIST_SAVES:
        raise NoStats
    return saves


def list_editors(days, **kargs):
    "Accounts that made or changed a list in the `days` before `end`."
    saves = _list_saves(kargs)
    since = kargs["end"] - timedelta(days=days)
    return len({row.author for row in saves if row.created >= since})


admin_range__list_editors_7d = functools.partial(list_editors, 7)
admin_range__list_editors_28d = functools.partial(list_editors, 28)


def admin_range__most_active_lists(**kargs):
    """The lists people saved changes to most in the `LIST_WINDOW_DAYS` before `end`, most first, as `[key, saves]`. Only
    for today, and only keys: the page reads the names, so a deleted or renamed list doesn't linger."""
    _today_only("admin_range__most_active_lists", kargs)
    saves: Counter[str] = Counter()
    for row in _list_saves(kargs):
        saves.update({c["key"] for c in json.loads(row.changes) if re.match(LIST_KEY, c["key"])})
    # More than are shown, as some will have been deleted.
    return [list(item) for item in sorted(saves.items(), key=lambda item: (-item[1], item[0]))[: MOST_ACTIVE_LISTS * 3]]


def _today_only(fn_name, kargs):
    """Raises NoStats unless this is the run's window for today, the only one shorter than a day: a snapshot has no
    history, and a backfill would stamp today's figures onto past days."""
    try:
        db, start, end = kargs["thingdb"], kargs["start"], kargs["end"]
    except KeyError as k:
        raise TypeError(f"{k} is a required argument for {fn_name}")
    if end - start >= timedelta(days=1):
        raise NoStats
    return db, start


def _once_a_day(name, start):
    "Raises NoStats if the day's count doc already has `name`."
    if name in (site.get().store.get(start.strftime("counts-%Y-%m-%d")) or {}):
        raise NoStats


def summarize_sizes(by_size: dict[int, int]) -> dict[str, int]:
    "How many things fall in each size range, the `total` and the `median` size, from how many there are of each size."
    total = sum(by_size.values())
    ranges = {"empty": (0, 0), "one": (1, 1), "to_5": (2, 5), "to_20": (6, 20), "to_100": (21, 100)}
    sizes = {name: sum(n for size, n in by_size.items() if low <= size <= high) for name, (low, high) in ranges.items()}
    sizes["over_100"] = sum(n for size, n in by_size.items() if size > 100)
    seen = median = 0
    for size in sorted(by_size):
        seen += by_size[size]
        median = size
        if seen * 2 >= total:
            break
    return sizes | {"total": total, "median": median}


def admin_range__list_sizes(**kargs):
    "Lists by number of items, and the median. Stored as a dict. From Solr, which has the sizes indexed; the database doesn't."
    from openlibrary.plugins.worksearch.search import get_solr

    _db, start = _today_only("admin_range__list_sizes", kargs)
    _once_a_day("list_sizes", start)
    # Without timeAllowed, which would let Solr answer with part of the counts.
    result = get_solr().select("type:list", rows=0, facets=["seed_count"], facet_limit=-1, _timeout=30, _pass_time_allowed=False)
    if not (facet := result.facets["seed_count"]):
        raise NoStats
    return summarize_sizes({int(item.value): item.count for item in facet})


LARGEST_SERIES = 10


def admin_range__series_sizes(**kargs):
    """Series by number of works, the median, how many `works` are in one, and the `largest` as `[key, works]`. Stored as a
    dict. The ids are looked up first, so every read of the large `work_ref` table is an index lookup."""
    db, start = _today_only("admin_range__series_sizes", kargs)
    _once_a_day("series_sizes", start)
    type_ids = {row.key: row.id for row in db.query("SELECT key, id FROM thing WHERE key IN ('/type/series', '/type/work')")}
    if "/type/series" not in type_ids:
        raise NoStats
    series = {row.id: row.key for row in db.query("SELECT id, key FROM thing WHERE type = $type_id", vars={"type_id": type_ids["/type/series"]})}
    # Infobase indexes the series each work names, as a reference under this property.
    prop = list(db.query("SELECT id FROM property WHERE type = $type_id AND name = 'series.series'", vars={"type_id": type_ids["/type/work"]}))
    if not prop or len(series) > MAX_CHANGED_RECORDS:
        raise NoStats
    works: dict[int, set[int]] = {series_id: set() for series_id in series}
    for batch in _batches(list(series)):
        sql = "SELECT value, thing_id FROM work_ref WHERE key_id = $key_id AND value IN $ids"
        for row in db.query(sql, vars={"key_id": prop[0].id, "ids": batch}):
            works[row.value].add(row.thing_id)
    largest = sorted(((series[i], len(w)) for i, w in works.items()), key=lambda item: (-item[1], item[0]))
    return summarize_sizes(Counter(len(w) for w in works.values())) | {
        "works": len(set().union(*works.values())),
        "largest": [[key, count] for key, count in largest[:LARGEST_SERIES] if count],
    }


def admin_range__list_activity(**kargs):
    """What people, not bots, did to lists between `start` and `end`: lists `created` and `deleted`, items `added` and
    `removed` by kind, and how many `people` made or changed one. Stored as a dict. Items are counted by comparing each
    saved revision with the one before it, so every way of changing a list counts the same; deleting a list doesn't count
    as removing its items."""
    created = deleted = 0
    added: Counter[str] = Counter()
    removed: Counter[str] = Counter()
    people = set()
    for author, saved, before in _changed_records("admin_range__list_activity", kargs, LIST_CHANGE, LIST_KEY):
        was_list = _ref(before.get("type")) == "/type/list"
        if _ref(saved.get("type")) != "/type/list":
            deleted += was_list
            continue
        people.add(author)
        if not before:
            created += 1
        elif not was_list:
            # An undeleted list gets its items back, which isn't someone adding them.
            continue
        now, then = _seed_keys(saved), _seed_keys(before)
        added.update(seed_kind(key) for key in now - then)
        removed.update(seed_kind(key) for key in then - now)
    return {"created": created, "deleted": deleted, "added": dict(added), "removed": dict(removed), "people": len(people)}


# How long a new list gets to grow before it's looked at.
LIST_GROWTH_DAYS = 7


def admin_range__list_growth(**kargs):
    """The lists made on the day that had a full `LIST_GROWTH_DAYS` behind it at `start`: how many, and how many held at
    least two and at least five items by then. Stored as a dict. Lists deleted by then are left out: most are spam.
    The answer is the same all day, so it's worked out once."""
    try:
        db, start = kargs["thingdb"], kargs["start"]
    except KeyError as k:
        raise TypeError(f"{k} is a required argument for admin_range__list_growth")
    day = "%Y-%m-%d"
    _once_a_day("list_growth", start)
    sql = "SELECT id, key FROM thing WHERE created >= $since AND created < $before"
    vars = {
        "since": (start - timedelta(days=LIST_GROWTH_DAYS + 1)).strftime(day),
        "before": (start - timedelta(days=LIST_GROWTH_DAYS)).strftime(day),
    }
    ids = [row.id for row in db.query(sql, vars=vars) if re.match(LIST_KEY, row.key)]
    if len(ids) > MAX_CHANGED_RECORDS:
        raise NoStats
    sizes = []
    for batch in _batches(ids):
        sql = """
            SELECT latest.data AS data FROM thing th
            CROSS JOIN LATERAL (
                SELECT d.data FROM version v
                JOIN transaction t ON t.id = v.transaction_id
                JOIN data d ON d.thing_id = v.thing_id AND d.revision = v.revision
                WHERE v.thing_id = th.id AND t.created < $until
                ORDER BY v.revision DESC LIMIT 1
            ) latest
            WHERE th.id IN $ids
        """
        docs = (json.loads(row.data) for row in db.query(sql, vars={"ids": batch, "until": start.strftime(day)}))
        sizes += [len(_seed_keys(doc)) for doc in docs if _ref(doc.get("type")) == "/type/list"]
    return {"created": len(sizes), "two": sum(size >= 2 for size in sizes), "five": sum(size >= 5 for size in sizes)}


def _work_series(doc: dict) -> set[str]:
    "The keys of the series a work's record names."
    edges = (edge for edge in _items(doc, "series") if isinstance(edge, dict))
    return {key for edge in edges if (key := _ref(edge.get("series")))}


def admin_range__series_activity(**kargs):
    """What people, not bots, did to series between `start` and `end`: series `created` and `deleted`, works `added` to and
    `removed` from them, and how many `people` did any of it. Stored as a dict."""
    counts: Counter[str] = Counter()
    people = set()
    for author, saved, before in _changed_records("admin_range__series_activity", kargs, SERIES_CHANGE, SERIES_KEY):
        now_type, then_type = _ref(saved.get("type")), _ref(before.get("type"))
        if now_type == "/type/series":
            counts["created"] += not before
        elif then_type == "/type/series":
            counts["deleted"] += 1
        # A work deleted or merged away isn't someone taking it out of a series.
        elif now_type == "/type/work" and saved.get("series") != before.get("series"):
            now, then = _work_series(saved), _work_series(before)
            # Works from before series had their own records hold other things in the field.
            if now == then:
                continue
            counts["added"] += len(now - then)
            counts["removed"] += len(then - now)
        else:
            continue
        people.add(author)
    return {name: counts[name] for name in ("created", "deleted", "added", "removed")} | {"people": len(people)}


# The reading log's preset shelves by `bookshelf_id`, as in `Bookshelves.PRESET_BOOKSHELVES_JSON`.
SHELVES = {1: "want_to_read", 2: "currently_reading", 3: "already_read", 4: "stopped_reading"}
STARS = ("1", "2", "3", "4", "5")
READING_LOG_TOP_DAYS = 28
READING_LOG_TOP = 10


def _readinglog_people(db, since, end) -> int:
    sql = """
        SELECT count(DISTINCT username) AS count FROM (
            SELECT username FROM bookshelves_books WHERE created >= $since AND created < $end AND bookshelf_id IN $shelves
            UNION ALL
            SELECT username FROM ratings WHERE created >= $since AND created < $end
        ) AS people
    """
    return db.query(sql, vars={"since": since, "end": end, "shelves": list(SHELVES)})[0].count


def admin_range__readinglog_activity(**kargs):
    """Books put on each reading log shelf (`shelved`) and ratings given by star (`rated`) between `start` and `end`, and
    how many `people` did either. Stored as a dict. Read from when each row was made: the reading log keeps no history, so a
    book moved since counts on its shelf now, and one taken off isn't counted. A day is close to exact only while it's recent."""
    db, start, end = _range_args("admin_range__readinglog_activity", kargs)
    span = {"start": start, "end": end, "shelves": list(SHELVES)}
    sql = "SELECT bookshelf_id, count(*) AS count FROM bookshelves_books WHERE created >= $start AND created < $end AND bookshelf_id IN $shelves GROUP BY 1"
    shelved = {row.bookshelf_id: row.count for row in db.query(sql, vars=span)}
    sql = "SELECT rating, count(*) AS count FROM ratings WHERE created >= $start AND created < $end GROUP BY 1"
    rated = {str(row.rating): row.count for row in db.query(sql, vars=span)}
    return {
        "shelved": {name: shelved.get(shelf_id, 0) for shelf_id, name in SHELVES.items()},
        "rated": {star: rated.get(star, 0) for star in STARS},
        "people": _readinglog_people(db, start, end),
    }


def readinglog_people(days, **kargs):
    "People who shelved or rated a book in the `days` before `end`."
    db, since, end = _window_args(f"admin_range__readinglog_people_{days}d", kargs, days)
    return _readinglog_people(db, since, end)


admin_range__readinglog_people_7d = functools.partial(readinglog_people, 7)
admin_range__readinglog_people_28d = functools.partial(readinglog_people, 28)


def admin_range__readinglog_totals(**kargs):
    """How many books are on each shelf (`shelves`) and ratings at each star (`stars`), and how many `readers` and `raters`
    there are, as the day starts. Stored as a dict. One day's totals less the next day's is that day's net change, which
    counts the books moved and taken off that the daily counts can't see."""
    db, start = _today_only("admin_range__readinglog_totals", kargs)
    _once_a_day("readinglog_totals", start)
    shelves = {row.bookshelf_id: row.count for row in db.query("SELECT bookshelf_id, count(*) AS count FROM bookshelves_books GROUP BY 1")}
    stars = {str(row.rating): row.count for row in db.query("SELECT rating, count(*) AS count FROM ratings GROUP BY 1")}
    return {
        "shelves": {name: shelves.get(shelf_id, 0) for shelf_id, name in SHELVES.items()},
        "stars": {star: stars.get(star, 0) for star in STARS},
        "readers": db.query("SELECT count(DISTINCT username) AS count FROM bookshelves_books")[0].count,
        "raters": db.query("SELECT count(DISTINCT username) AS count FROM ratings")[0].count,
    }


def admin_range__readinglog_top(**kargs):
    """The works put on Want to Read and Already Read most, and rated most, in the `READING_LOG_TOP_DAYS` before `end`, as
    `[key, count]`. Stored as a dict of those three. Only keys: the page reads the titles."""
    db, start = _today_only("admin_range__readinglog_top", kargs)
    _once_a_day("readinglog_top", start)
    span = {"since": kargs["end"] - timedelta(days=READING_LOG_TOP_DAYS), "limit": READING_LOG_TOP * 2}

    def top(sql: str, **vars) -> list:
        return [[f"/works/OL{row.work_id}W", row.count] for row in db.query(sql, vars=span | vars)]

    shelved = (
        "SELECT work_id, count(*) AS count FROM bookshelves_books WHERE created >= $since AND bookshelf_id = $shelf GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT $limit"
    )
    return {
        "want_to_read": top(shelved, shelf=1),
        "already_read": top(shelved, shelf=3),
        "rated": top("SELECT work_id, count(*) AS count FROM ratings WHERE created >= $since GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT $limit"),
    }


def admin_range__covers(**kargs):
    "Queries the number of covers added between `start` and `end`"
    try:
        start = kargs["start"].strftime("%Y-%m-%d")
        end = kargs["end"].strftime("%Y-%m-%d %H:%M:%S")
        db = kargs["coverdb"]
    except KeyError as k:
        raise TypeError(f"{k} is a required argument for admin_range__covers")
    # Match the parameterized form used by sibling admin_range__* helpers in
    # this module (see admin_range__bot_edits). `start`
    # and `end` are derived from `datetime.strftime` so they are not directly
    # user-controllable today, but using `vars=` keeps this consistent with
    # the parameterized convention and removes the f-string footgun if a
    # future caller passes raw input.
    q1 = "SELECT count(*) as count FROM cover WHERE created >= $start AND created < $end"
    result = db.query(q1, vars={"start": start, "end": end})
    count = result[0].count
    return count


admin_range__works = functools.partial(single_thing_skeleton, type="work")
admin_range__editions = functools.partial(single_thing_skeleton, type="edition")
admin_range__authors = functools.partial(single_thing_skeleton, type="author")
admin_range__lists = functools.partial(single_thing_skeleton, type="list")
admin_range__members = functools.partial(single_thing_skeleton, type="user")


def admin_total__authors(**kargs):
    db = kargs["thingdb"]
    return _count_things(db, "/type/author")


def admin_total__lists(**kargs):
    try:
        db = kargs["thingdb"]
    except KeyError as k:
        raise TypeError(f"{k} is a required argument for admin_total__lists")
    # Computing total number of lists
    q1 = "SELECT id as id from thing where key='/type/list'"
    result = db.query(q1)
    try:
        kid = result[0].id
    except IndexError:
        raise InvalidType("No id for type '/type/list' in the database")
    q2 = "select count(*) as count from thing where type=%d" % kid
    result = db.query(q2)
    total_lists = result[0].count
    return total_lists


def admin_total__series(**kargs):
    return _count_things(kargs["thingdb"], "/type/series")


def admin_total__covers(**kargs):
    db = kargs["coverdb"]
    return db.query("SELECT count(*) as count FROM cover")[0].count


def admin_total__works(**kargs):
    db = kargs["thingdb"]
    return _count_things(db, "/type/work")


def admin_total__editions(**kargs):
    db = kargs["thingdb"]
    return _count_things(db, "/type/edition")


def _count_things(db, type):
    type_id = db.where("thing", key=type)[0].id
    result = db.query("SELECT count(*) as count FROM thing WHERE type=$type_id", vars=locals())
    return result[0].count


def _query_count(db, table, type, property, distinct=False):
    type_id = db.where("thing", key=type)[0].id
    key_id = db.where("property", type=type_id, name=property)[0].id
    if distinct:
        what = "count(distinct(thing_id)) as count"
    else:
        what = "count(thing_id) as count"
    result = db.select(table, what=what, where="key_id=$key_id", vars={"key_id": key_id})
    return result[0].count


def admin_total__members(**kargs):
    db = kargs["thingdb"]
    return _count_things(db, "/type/user")
