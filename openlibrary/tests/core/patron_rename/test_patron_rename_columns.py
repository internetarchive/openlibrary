"""Drift guard: every string column in a patron-data table is classified.

`openlibrary.core.patron_rename.USERNAME_COLUMNS` only moves what it lists, and
`Account.anonymize` only clears what it is told to. The gap that stranded
``provider_tokens.username`` (#13685) was that a new username column was added and
nobody updated either list. This test closes that class of bug by enumerating by
effect, not by name: it reads the two schema files and fails if any string-typed
column in a patron-data table is not explicitly classified as a username column,
a JSON username blob, or a recorded non-username column.

A companion check (`test_no_identity_column_escapes_classification`) scans every
table in both schema files -- not just the ones already known -- for a column whose
name denotes a patron identity (bare username, key-form ``user_key``, or a synonym),
closing the brand-new-table case that let ``waitingloan.user_key`` and, earlier,
``provider_tokens.username`` slip past.

Known limitations: this parses ``CREATE TABLE`` blocks only, so a column added by a
later ``ALTER TABLE`` would be invisible (Open Library edits the schema files in
place, so this does not happen today); and a patron identity stored on a brand-new
table under a name matching none of `_IDENTITY_NAME_TOKENS` is caught only once that
table is reachable through `USERNAME_COLUMNS`.
"""

import re
from pathlib import Path

from openlibrary.core.patron_rename import (
    JSON_USERNAME_COLUMNS,
    PATRON_DATA_TABLES,
    USERNAME_COLUMNS,
    AnonymizeDisposition,
)

# String-capable column types -- the only ones that can hold a username.
_STRING_TYPES = ("text", "varchar", "char", "character", "citext", "json", "jsonb")

# Column-name prefixes that denote a patron's identity wherever they appear in the
# schema -- bare username, key-form (user_key = /people/{username}), or a synonym.
# A column whose name starts with one of these must be classified or excluded.
_IDENTITY_NAME_TOKENS = (
    "username",
    "submitter",
    "reviewer",
    "subscriber",
    "publisher",
    "user_key",
    "userid",
    "user_id",
    "owner",
    "author",
    "creator",
    "created_by",
    "patron",
    "member",
)

# Identity columns deliberately NOT moved as a value: integer FKs to thing.id,
# which a key rename never touches, so attribution survives without a move.
EXCLUDED_IDENTITY_COLUMNS = {
    ("transaction", "author_id"),
    ("transaction_details", "author_id"),
}

_CORE = Path(__file__).resolve().parents[3] / "core"
_SCHEMA_FILES = (_CORE / "schema.sql", _CORE / "infobase_schema.sql")

# String columns in patron-data tables that are deliberately NOT a patron's
# username. Listing them (rather than a blanket skip) is the point: a new string
# column is unclassified until someone decides which bucket it belongs in.
NOT_USERNAME_COLUMNS = {
    ("bestbooks", "topic"),
    ("bestbooks", "comment"),
    ("booknotes", "notes"),
    ("bookshelves_events", "event_date"),
    ("bookshelves_events", "data"),
    ("community_edits_queue", "title"),
    ("community_edits_queue", "url"),
    ("import_batch", "name"),
    ("import_item", "status"),
    ("import_item", "error"),
    ("import_item", "ia_id"),
    ("import_item", "data"),
    ("import_item", "ol_key"),
    ("import_item", "comments"),
    ("likes", "key"),
    ("provider_tokens", "provider_name"),
    ("provider_tokens", "access_token"),
    ("provider_tokens", "refresh_token"),
    ("provider_tokens", "scope"),
    ("waitingloan", "book_key"),
    ("waitingloan", "status"),
}

_CONSTRAINT_STARTS = ("primary", "unique", "foreign", "constraint", "check", "references")


def _table_columns(sql: str) -> dict[str, list[tuple[str, str]]]:
    """Map each table to its ``(column, type)`` pairs, skipping constraint lines."""
    tables: dict[str, list[tuple[str, str]]] = {}
    for match in re.finditer(r"create\s+table\s+(\w+)\s*\((.*?)\n\s*\)\s*;", sql, re.IGNORECASE | re.DOTALL):
        name = match.group(1).lower()
        columns: list[tuple[str, str]] = []
        for raw in match.group(2).splitlines():
            line = raw.strip().rstrip(",")
            if not line:
                continue
            parts = line.split()
            if len(parts) < 2 or parts[0].lower() in _CONSTRAINT_STARTS:
                continue
            columns.append((parts[0], parts[1].lower()))
        tables[name] = columns
    return tables


def _all_tables() -> dict[str, list[tuple[str, str]]]:
    tables: dict[str, list[tuple[str, str]]] = {}
    for path in _SCHEMA_FILES:
        tables.update(_table_columns(path.read_text()))
    return tables


def test_every_patron_table_exists_in_schema():
    tables = _all_tables()
    missing = sorted(PATRON_DATA_TABLES - tables.keys())
    assert not missing, f"patron-data tables not found in schema: {missing}"


def test_username_columns_exist_in_schema():
    tables = _all_tables()
    for col in USERNAME_COLUMNS:
        names = {name for name, _type in tables.get(col.table, [])}
        assert col.column in names, f"{col.table}.{col.column} in USERNAME_COLUMNS is not a column of {col.table}"


def test_no_identity_column_escapes_classification():
    """Catch the whole #13685 class: a patron-identity column on ANY table.

    The enumerate-by-effect test only inspects tables already in USERNAME_COLUMNS,
    so it cannot see a brand-new table (how ``waitingloan.user_key`` and, earlier,
    ``provider_tokens.username`` were missed). This scans every table in both
    schema files for a column whose name denotes a patron identity -- bare
    username, key-form (``user_key``), or a synonym (``author``, ``owner``, ...) --
    and fails unless each is classified in USERNAME_COLUMNS / JSON_USERNAME_COLUMNS
    or listed in EXCLUDED_IDENTITY_COLUMNS with a reason.
    """
    tables = _all_tables()
    classified = {(c.table, c.column) for c in USERNAME_COLUMNS} | set(JSON_USERNAME_COLUMNS) | EXCLUDED_IDENTITY_COLUMNS
    unclassified = [
        f"{table}.{column}"
        for table, columns in tables.items()
        for column, _type in columns
        if any(column.lower().startswith(tok) for tok in _IDENTITY_NAME_TOKENS) and (table, column) not in classified
    ]
    assert not unclassified, (
        "Unclassified patron-identity column(s): "
        f"{sorted(unclassified)}. Add each to patron_rename.USERNAME_COLUMNS with "
        "its disposition and form, or to EXCLUDED_IDENTITY_COLUMNS with a reason "
        "(e.g. an integer FK to thing.id that a key rename never touches)."
    )


def test_anonymize_excludes_only_the_pending_columns():
    """Rename and anonymize drive the one USERNAME_COLUMNS list, so anonymize can
    only ever skip the columns marked PENDING. Pin that set here: changing a
    column's deletion disposition has to be a deliberate edit, not a silent drift.
    """
    pending = {(c.table, c.column) for c in USERNAME_COLUMNS if c.anonymize is AnonymizeDisposition.PENDING}
    assert pending == {
        ("import_batch", "submitter"),
        ("import_item", "submitter"),
        ("provider_tokens", "username"),
    }


def test_no_unclassified_string_column_in_patron_tables():
    """Enumerate by effect: a new username column cannot slip in unnoticed."""
    tables = _all_tables()
    username = {(c.table, c.column) for c in USERNAME_COLUMNS}
    json_username = set(JSON_USERNAME_COLUMNS)
    classified = username | json_username | NOT_USERNAME_COLUMNS

    unclassified = []
    for table in sorted(PATRON_DATA_TABLES):
        for column, col_type in tables.get(table, []):
            if any(col_type.startswith(t) for t in _STRING_TYPES) and (table, column) not in classified:
                unclassified.append(f"{table}.{column} ({col_type})")

    assert not unclassified, (
        "Unclassified string column(s) in patron-data tables: "
        f"{unclassified}. Add each to patron_rename.USERNAME_COLUMNS (moved on "
        "rename; reassigned/deleted/pending on anonymize) or to this test's "
        "NOT_USERNAME_COLUMNS if it never holds a patron's username."
    )
