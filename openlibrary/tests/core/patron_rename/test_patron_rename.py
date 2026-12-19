"""Integration tests for the patron-rename backend foundation (#13480).

Run with ``pytest -m integration``; they stand up a real postgres loaded with
both schema files (see this package's conftest).
"""

import asyncio

import pytest
from psycopg.errors import UniqueViolation
from psycopg.types.json import Json

from openlibrary.accounts.model import Account
from openlibrary.core.async_db import connection, fetch_val
from openlibrary.core.patron_rename import (
    USERNAME_COLUMNS,
    AnonymizeDisposition,
    UsernameConflict,
    anonymize_patron_tables,
    count_patron_edits,
    identity_value,
    rename_patron_username,
)

OLD = "oldname"
NEW = "newname"
BYSTANDER = "bystander"


async def _seed_patron(conn, username: str) -> None:
    """Insert one row naming ``username`` in every username-bearing table."""
    await conn.execute("INSERT INTO ratings (username, work_id, rating) VALUES (%s, 1, 5)", (username,))
    await conn.execute("INSERT INTO observations (username, work_id, observation_type, observation_value) VALUES (%s, 1, 1, 1)", (username,))
    await conn.execute("INSERT INTO bookshelves_books (username, work_id, bookshelf_id) VALUES (%s, 1, 1)", (username,))
    await conn.execute("INSERT INTO bookshelves_events (username, work_id, edition_id, event_type, event_date) VALUES (%s, 1, 1, 1, '2026-01-01')", (username,))
    await conn.execute("INSERT INTO booknotes (username, work_id, notes) VALUES (%s, 1, 'note')", (username,))
    await conn.execute("INSERT INTO bestbooks (username, work_id, topic, comment) VALUES (%s, 1, 'topic', 'c')", (username,))
    await conn.execute("INSERT INTO likes (username, key, value) VALUES (%s, '/list/1', 1)", (username,))
    await conn.execute("INSERT INTO yearly_reading_goals (username, year, target) VALUES (%s, 2026, 10)", (username,))
    # follows: the patron both follows and is followed.
    await conn.execute("INSERT INTO follows (subscriber, publisher, disabled) VALUES (%s, 'author_x', false)", (username,))
    await conn.execute("INSERT INTO follows (subscriber, publisher, disabled) VALUES ('fan_y', %s, false)", (username,))
    # merge requests: as submitter, as reviewer, and as a comment author.
    await conn.execute("INSERT INTO community_edits_queue (submitter, url, status) VALUES (%s, 'http://x/1', 1)", (username,))
    await conn.execute("INSERT INTO community_edits_queue (submitter, reviewer, url, status) VALUES ('someone', %s, 'http://x/2', 2)", (username,))
    await conn.execute(
        "INSERT INTO community_edits_queue (submitter, url, status, comments) VALUES ('someone', 'http://x/3', 1, %s)",
        (Json({"comments": [{"username": username, "message": "hi"}]}),),
    )
    # lending waitlist: the patron is stored in key form /people/{username}.
    await conn.execute("INSERT INTO waitingloan (book_key, user_key, status) VALUES ('/books/OL1M', %s, 'waiting')", (f"/people/{username}",))
    # pending-disposition tables (moved by rename, untouched by anonymize).
    await conn.execute("INSERT INTO import_batch (name, submitter) VALUES ('b', %s)", (username,))
    await conn.execute("INSERT INTO import_item (ia_id, submitter) VALUES ('ia1', %s)", (username,))
    await conn.execute("INSERT INTO provider_tokens (username, provider_name, access_token) VALUES (%s, 'prov', 'secret-fernet')", (username,))


async def _count(column_table: str, column: str, value: str) -> int:
    return await fetch_val(f"SELECT count(*) FROM {column_table} WHERE {column} = %(v)s", {"v": value})


@pytest.mark.integration
class TestRenamePrimitive:
    @pytest.mark.asyncio
    async def test_rename_moves_every_table_and_leaves_bystander(self, pg_db):
        async with connection() as conn:
            await _seed_patron(conn, OLD)
            await _seed_patron(conn, BYSTANDER)

        counts = await rename_patron_username(OLD, NEW)

        # Every listed column moved from OLD to NEW (in whatever form it stores).
        for col in USERNAME_COLUMNS:
            assert await _count(col.table, col.column, identity_value(col, OLD)) == 0, f"{col.table}.{col.column} still names OLD"
            assert await _count(col.table, col.column, identity_value(col, NEW)) >= 1, f"{col.table}.{col.column} did not gain NEW"
        # Comment authorship reattributed.
        assert counts["community_edits_queue.comments"] == 1
        assert await fetch_val("SELECT count(*) FROM community_edits_queue WHERE comments::text LIKE %(p)s", {"p": f'%"{OLD}"%'}) == 0
        assert await fetch_val("SELECT count(*) FROM community_edits_queue WHERE comments::text LIKE %(p)s", {"p": f'%"{NEW}"%'}) == 1
        # Bystander untouched.
        for col in USERNAME_COLUMNS:
            assert await _count(col.table, col.column, identity_value(col, BYSTANDER)) >= 1, f"bystander lost {col.table}.{col.column}"

    @pytest.mark.asyncio
    async def test_dry_run_reports_counts_but_changes_nothing(self, pg_db):
        async with connection() as conn:
            await _seed_patron(conn, OLD)

        counts = await rename_patron_username(OLD, NEW, _test=True)

        assert counts["ratings.username"] == 1
        assert counts["follows.subscriber"] == 1
        assert counts["follows.publisher"] == 1
        assert counts["community_edits_queue.comments"] == 1
        # Nothing persisted.
        for col in USERNAME_COLUMNS:
            assert await _count(col.table, col.column, identity_value(col, OLD)) >= 1
            assert await _count(col.table, col.column, identity_value(col, NEW)) == 0

    @pytest.mark.asyncio
    async def test_collision_raises_and_rolls_back_everything(self, pg_db):
        async with connection() as conn:
            await _seed_patron(conn, OLD)
            # NEW already owns the ratings row OLD would move onto (PK username, work_id).
            await conn.execute("INSERT INTO ratings (username, work_id, rating) VALUES (%s, 1, 3)", (NEW,))

        with pytest.raises(UsernameConflict):
            await rename_patron_username(OLD, NEW)

        # An earlier table in the loop (bestbooks) must be rolled back, not left moved.
        assert await _count("bestbooks", "username", OLD) == 1
        assert await _count("bestbooks", "username", NEW) == 0
        # OLD's ratings untouched; NEW keeps only its own pre-existing row.
        assert await _count("ratings", "username", OLD) == 1
        assert await fetch_val("SELECT rating FROM ratings WHERE username = %(v)s", {"v": NEW}) == 3

    @pytest.mark.asyncio
    async def test_refuses_when_target_owns_rows_in_an_unconstrained_table(self, pg_db):
        # bookshelves_events has a serial PK, so moving OLD onto NEW raises no
        # UniqueViolation; without the availability pre-check the two patrons'
        # event rows would silently merge and commit as success.
        async with connection() as conn:
            await conn.execute(
                "INSERT INTO bookshelves_events (username, work_id, edition_id, event_type, event_date) VALUES (%s, 1, 1, 1, '2026-01-01')", (OLD,)
            )
            await conn.execute(
                "INSERT INTO bookshelves_events (username, work_id, edition_id, event_type, event_date) VALUES (%s, 2, 2, 1, '2026-01-02')", (NEW,)
            )

        with pytest.raises(UsernameConflict):
            await rename_patron_username(OLD, NEW)

        # No merge: each patron still owns exactly their own row.
        assert await _count("bookshelves_events", "username", OLD) == 1
        assert await _count("bookshelves_events", "username", NEW) == 1

    @pytest.mark.asyncio
    async def test_comment_rewrite_tolerates_a_malformed_blob(self, pg_db):
        # A legacy/corrupt comments blob must not abort the whole rename.
        async with connection() as conn:
            await conn.execute(
                "INSERT INTO community_edits_queue (submitter, url, status, comments) VALUES ('x', 'http://x/9', 1, %s)",
                (Json({"comments": "oops-not-an-array"}),),
            )
            await conn.execute(
                "INSERT INTO community_edits_queue (submitter, url, status, comments) VALUES (%s, 'http://x/10', 1, %s)",
                (OLD, Json({"comments": [{"username": OLD, "message": "hi"}]})),
            )

        counts = await rename_patron_username(OLD, NEW)

        assert counts["community_edits_queue.comments"] == 1
        assert await fetch_val("SELECT count(*) FROM community_edits_queue WHERE comments::text LIKE %(p)s", {"p": f'%"{NEW}"%'}) == 1

    @pytest.mark.asyncio
    async def test_self_rename_is_a_noop(self, pg_db):
        # new == old would make the availability pre-check match the patron's own
        # rows and wrongly raise; it must short-circuit to a harmless no-op.
        async with connection() as conn:
            await _seed_patron(conn, OLD)

        assert await rename_patron_username(OLD, OLD) == {}
        assert await _count("ratings", "username", OLD) == 1

    @pytest.mark.asyncio
    async def test_concurrent_rename_to_same_target_serializes(self, pg_db):
        # Under READ COMMITTED the availability pre-check cannot see a concurrent
        # rename's uncommitted rows, so two patrons could both pass it and merge
        # onto one name. A transaction-scoped advisory lock on the target name
        # serializes them: while the lock is held, the rename must block.
        async with connection() as conn:
            await _seed_patron(conn, OLD)

        # Needs two concurrent pooled connections (holder + rename); the pool's
        # max_size is 2. If that is ever lowered to 1 the rename would block on
        # pool checkout, not the lock, and this test would pass even unlocked.
        async with connection() as holder:
            await holder.execute("SELECT pg_advisory_xact_lock(hashtext(%(new)s))", {"new": NEW})
            task = asyncio.create_task(rename_patron_username(OLD, NEW))
            await asyncio.sleep(0.3)
            assert not task.done(), "rename did not wait on the target-name lock"

        # Holder's transaction ended and released the lock; the rename proceeds.
        counts = await asyncio.wait_for(task, timeout=5)
        assert counts["ratings.username"] == 1
        assert await _count("ratings", "username", NEW) == 1


@pytest.mark.integration
class TestAnonymizeCoverage:
    @pytest.mark.asyncio
    async def test_anonymize_clears_every_covered_table_and_defers_pending(self, pg_db, monkeypatch):
        async with connection() as conn:
            await _seed_patron(conn, OLD)
            await _seed_patron(conn, BYSTANDER)

        account = Account(_key=f"/people/{OLD}")
        # get_activation_link hits the Infobase store, absent here; falling through
        # to a generated uuid is enough to exercise table coverage.
        monkeypatch.setattr(Account, "get_activation_link", lambda self: None)
        result = await account._anonymize_tables(test=False)

        reassign = [c for c in USERNAME_COLUMNS if c.anonymize is AnonymizeDisposition.REASSIGN]
        delete = [c for c in USERNAME_COLUMNS if c.anonymize is AnonymizeDisposition.DELETE]
        pending = [c for c in USERNAME_COLUMNS if c.anonymize is AnonymizeDisposition.PENDING]

        # No covered (reassign/delete) table still names the patron.
        for col in reassign + delete:
            assert await _count(col.table, col.column, identity_value(col, OLD)) == 0, f"anonymize left OLD in {col.table}.{col.column}"
        # Reassigned rows live under the generated placeholder; deleted rows are gone.
        for col in reassign:
            assert await _count(col.table, col.column, identity_value(col, result["new_username"])) >= 1
        for col in delete:
            assert await _count(col.table, col.column, identity_value(col, result["new_username"])) == 0
        # Pending tables are deliberately untouched until a disposition is decided.
        for col in pending:
            assert await _count(col.table, col.column, identity_value(col, OLD)) == 1, f"anonymize touched pending {col.table}.{col.column}"
        # Comment authorship reattributed; bystander untouched.
        assert await fetch_val("SELECT count(*) FROM community_edits_queue WHERE comments::text LIKE %(p)s", {"p": f'%"{OLD}"%'}) == 0
        for col in USERNAME_COLUMNS:
            assert await _count(col.table, col.column, identity_value(col, BYSTANDER)) >= 1

    @pytest.mark.asyncio
    async def test_anonymize_is_atomic_on_failure(self, pg_db):
        # A mid-pass failure must roll back every table, so an interrupted
        # deletion can never split a patron across two anonymous identities. Seed
        # the placeholder into ratings so a late column (ratings) collides after
        # an early one (booknotes, a DELETE) has already run in the same txn.
        placeholder = "anonymous-collide"
        async with connection() as conn:
            await _seed_patron(conn, OLD)
            await conn.execute("INSERT INTO ratings (username, work_id, rating) VALUES (%s, 1, 3)", (placeholder,))

        with pytest.raises(UniqueViolation):
            await anonymize_patron_tables(OLD, placeholder)

        # Nothing committed: the early DELETE (booknotes) and the moves are undone.
        assert await _count("booknotes", "username", OLD) == 1
        assert await _count("bestbooks", "username", OLD) == 1
        assert await _count("ratings", "username", OLD) == 1


@pytest.mark.integration
class TestEditCount:
    @pytest.mark.asyncio
    async def test_counts_transactions_by_author(self, pg_db):
        async with connection() as conn:
            row = await (await conn.execute("INSERT INTO thing (key) VALUES (%s) RETURNING id", (f"/people/{OLD}",))).fetchone()
            author_id = row["id"]
            other = await (await conn.execute("INSERT INTO thing (key) VALUES (%s) RETURNING id", (f"/people/{BYSTANDER}",))).fetchone()
            for _ in range(3):
                await conn.execute("INSERT INTO transaction (action, author_id) VALUES ('edit', %s)", (author_id,))
            await conn.execute("INSERT INTO transaction (action, author_id) VALUES ('edit', %s)", (other["id"],))

        assert await count_patron_edits(OLD) == 3
        assert await count_patron_edits("nobody-here") == 0
