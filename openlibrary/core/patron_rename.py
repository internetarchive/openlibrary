"""Backend foundation for changing (or anonymizing) a patron's username.

A patron's username is scattered across every table that records who did
something -- their reading log, ratings, follows, likes, merge requests, reading
goals, and the import batches they queued. `USERNAME_COLUMNS` is the one place
that enumerates them, so a rename moves all of them in a single transaction and
`openlibrary/tests/core/patron_rename/` fails loudly when a new string column
appears in those tables that nobody classified -- the gap that let
`provider_tokens.username` (#13685) be silently missed by `Account.anonymize`.

See internetarchive/openlibrary#13480.
"""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING, Any, NamedTuple

from psycopg.errors import UniqueViolation

from openlibrary.core.async_db import connection, fetch_val
from openlibrary.core.edits import reattribute_comment_usernames

if TYPE_CHECKING:
    from psycopg import AsyncConnection


class AnonymizeDisposition(Enum):
    """What `Account.anonymize` does with a username-bearing row.

    A rename always *moves* every row to the new name; anonymize (account
    deletion) instead applies one of these per column. The split matters:
    booknotes are moved on rename but deleted on anonymize, and a credential
    table must never be carried onto the de-identified placeholder.
    """

    REASSIGN = "reassign"  # move the value to the anonymous-{uuid} placeholder
    DELETE = "delete"  # drop the row
    PENDING = "pending"  # anonymize disposition not yet decided (see the column's note)


class UsernameForm(Enum):
    """How a patron's identity is stored in the column.

    Most columns hold the bare username; a few hold the Infogami key form
    ``/people/{username}`` (e.g. the lending waitlist). The walker and the
    availability check transform the value accordingly, so a key-form column
    is moved as faithfully as a bare one.
    """

    BARE = "bare"
    KEY = "key"


class UsernameColumn(NamedTuple):
    table: str
    column: str
    anonymize: AnonymizeDisposition
    form: UsernameForm = UsernameForm.BARE


_REASSIGN = AnonymizeDisposition.REASSIGN
_DELETE = AnonymizeDisposition.DELETE
_PENDING = AnonymizeDisposition.PENDING
_KEY = UsernameForm.KEY

# Every (table, column) that holds a patron's identity as a value. A rename moves
# all of them; `anonymize` applies each one's disposition. PENDING rows are moved
# by a rename but deliberately left for a rename-only pass until a decision is
# recorded, so the account-deletion path is not changed speculatively:
#   - provider_tokens.username: on deletion the OL row must be dropped AND the
#     grant revoked at the provider (a retained live credential is worse than a
#     stranded name); that is a security decision, tracked as #13480 D3.
#   - import_{batch,item}.submitter: catalog provenance; a provenance/product
#     decision, tracked as #13480 D2.
# `transaction.author_id` (and `transaction_details.author_id`) also identify a
# patron, but as an integer FK to `thing.id`, which a key rename never touches, so
# attribution survives for free and there is nothing to move here.
USERNAME_COLUMNS: tuple[UsernameColumn, ...] = (
    UsernameColumn("bestbooks", "username", _REASSIGN),
    UsernameColumn("booknotes", "username", _DELETE),
    UsernameColumn("bookshelves_books", "username", _REASSIGN),
    UsernameColumn("bookshelves_events", "username", _REASSIGN),
    UsernameColumn("community_edits_queue", "reviewer", _REASSIGN),
    UsernameColumn("community_edits_queue", "submitter", _REASSIGN),
    UsernameColumn("follows", "publisher", _REASSIGN),
    UsernameColumn("follows", "subscriber", _REASSIGN),
    UsernameColumn("import_batch", "submitter", _PENDING),
    UsernameColumn("import_item", "submitter", _PENDING),
    UsernameColumn("likes", "username", _REASSIGN),
    UsernameColumn("observations", "username", _REASSIGN),
    UsernameColumn("provider_tokens", "username", _PENDING),
    UsernameColumn("ratings", "username", _REASSIGN),
    # The lending waitlist stores the patron as the key form /people/{username}.
    # A rename must move it or the patron loses their queue position; on deletion
    # the row is dropped -- a deleted account can't borrow, and reassigning it to
    # the anonymous placeholder would strand a phantom that blocks real patrons.
    UsernameColumn("waitingloan", "user_key", _DELETE, _KEY),
    UsernameColumn("yearly_reading_goals", "username", _REASSIGN),
)


def identity_value(column: UsernameColumn, username: str) -> str:
    """The value `username` takes in `column` -- bare, or the ``/people/`` key form."""
    return f"/people/{username}" if column.form is UsernameForm.KEY else username


# A username can also hide inside a JSON column. `community_edits_queue.comments`
# is `{"comments": [{"username": ..., "message": ...}, ...]}`, rewritten by
# `reattribute_comment_usernames` rather than a column UPDATE.
JSON_USERNAME_COLUMNS: tuple[tuple[str, str], ...] = (("community_edits_queue", "comments"),)

# The tables a patron's identity reaches into. The drift guard enumerates the
# string columns of exactly these tables.
PATRON_DATA_TABLES: frozenset[str] = frozenset(c.table for c in USERNAME_COLUMNS)


class UsernameConflict(Exception):
    """`new_username` already owns a row that a moved row would collide with.

    The rename refuses rather than merging two patrons' data; nothing is moved.
    """


async def _apply_username_columns(conn: AsyncConnection[Any], username: str, new_username: str, *, anonymize: bool) -> dict[str, int]:
    """Apply every `USERNAME_COLUMNS` entry on `conn`, inside the caller's transaction.

    This is the one place both the rename and the account-deletion paths touch a
    patron's username, so the two can never cover different tables: a rename moves
    every column onto `new_username`; anonymize applies each column's disposition
    (REASSIGN moves it, DELETE drops the row, PENDING is left alone). Returns the
    rows affected per ``"table.column"`` (plus the comment-blob rewrite).
    """
    counts: dict[str, int] = {}
    for col in USERNAME_COLUMNS:
        if anonymize and col.anonymize is _PENDING:
            continue
        old_value = identity_value(col, username)
        if anonymize and col.anonymize is _DELETE:
            cursor = await conn.execute(f"DELETE FROM {col.table} WHERE {col.column} = %(old)s", {"old": old_value})
        else:
            cursor = await conn.execute(
                f"UPDATE {col.table} SET {col.column} = %(new)s WHERE {col.column} = %(old)s",
                {"new": identity_value(col, new_username), "old": old_value},
            )
        counts[f"{col.table}.{col.column}"] = cursor.rowcount
    counts["community_edits_queue.comments"] = await reattribute_comment_usernames(conn, username, new_username)
    return counts


async def rename_patron_username(username: str, new_username: str, *, _test: bool = False) -> dict[str, int]:
    """Move every row naming `username` onto `new_username`, or move none.

    One transaction across all of `USERNAME_COLUMNS` plus the comment-author
    rewrite: a half-renamed patron cannot be undone by reverting code, so the
    only acceptable failure is that nothing happened. Returns the rows moved per
    ``"table.column"`` (plus ``"community_edits_queue.comments"``).

    Raises `UsernameConflict` if `new_username` is not free. The target must own
    no rows at all: a column unique index would reject a direct collision, but
    the serial-keyed tables (reading-log events, merge requests) would silently
    MERGE two patrons' rows instead, so availability is checked up front. The
    pool runs at READ COMMITTED, so the check alone cannot see a concurrent
    rename's uncommitted rows; a transaction-scoped advisory lock on the target
    name serializes renames onto the same name, so the loser's check sees the
    winner's committed rows and refuses.

    The lock serializes only renames onto the same name; it does not stop a still
    active patron who legitimately holds `new_username`, or a fresh signup, from
    writing rows between the check and the commit. The caller must first reserve
    the name on the identity record (the Infogami key rename, a later slice), so
    this primitive is only ever handed a target no live patron owns.
    """
    if new_username == username:
        return {}
    counts: dict[str, int] = {}
    async with connection() as conn:
        try:
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%(new)s))", {"new": new_username})
            for col in USERNAME_COLUMNS:
                owned = await (
                    await conn.execute(
                        f"SELECT 1 FROM {col.table} WHERE {col.column} = %(new)s LIMIT 1",
                        {"new": identity_value(col, new_username)},
                    )
                ).fetchone()
                if owned:
                    raise UsernameConflict(f"{new_username!r} already owns rows in {col.table}; a rename would merge two patrons")
            counts = await _apply_username_columns(conn, username, new_username, anonymize=False)
            if _test:
                await conn.rollback()
        except UniqueViolation as exc:
            raise UsernameConflict(f"{new_username!r} already owns a row that {username!r} would move onto") from exc
    return counts


async def anonymize_patron_tables(username: str, new_username: str, *, _test: bool = False) -> dict[str, int]:
    """Scrub `username` from every table on account deletion, in one transaction.

    Drives the same `USERNAME_COLUMNS` as `rename_patron_username`, so the deletion
    and rename paths can never cover different tables. Each column's
    `AnonymizeDisposition` decides the operation: REASSIGN moves the value to
    `new_username` (the ``anonymous-{uuid}`` placeholder), DELETE drops the row, and
    PENDING is left untouched until its disposition is decided.

    Atomic: a failure part way through rolls back every table, so an interrupted
    deletion can never split one patron across two ``anonymous-*`` identities.
    Returns the rows affected per ``"table.column"`` (plus the comment-blob rewrite).
    """
    async with connection() as conn:
        counts = await _apply_username_columns(conn, username, new_username, anonymize=True)
        if _test:
            await conn.rollback()
    return counts


async def count_patron_edits(username: str) -> int:
    """How many edits are attributed to the patron.

    Attribution is an integer FK (`transaction.author_id` -> the `thing.id` of
    `/people/{username}`), so this is one indexed count, not a page-by-page walk
    of the recent-changes feed. The eligibility gate reads it to keep a
    heavily-edited account out of a patron-facing rename.
    """
    count = await fetch_val(
        "SELECT count(*) FROM transaction WHERE author_id = (SELECT id FROM thing WHERE key = %(key)s)",
        {"key": f"/people/{username}"},
    )
    return count or 0
