"""Unit and integration tests for the async ``import_projects`` model (#14961).

Unit tests patch the ``async_db`` helpers and assert query text and params.
Integration tests (``Test*Integration``) run the methods against real postgres
via the ``pg_db`` fixture. See ``docs/core/database.md`` for the pattern.

``TestMigrationDrift`` guards the operator-run migration DDL against the
canonical copy in ``openlibrary/core/schema.sql``.
"""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from psycopg.errors import UniqueViolation

from openlibrary.core.async_db import execute as async_execute
from openlibrary.core.import_projects import ImportProject, ImportProjects

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SCHEMA_SQL = _REPO_ROOT / "openlibrary" / "core" / "schema.sql"
_INFOBASE_SCHEMA_SQL = _REPO_ROOT / "openlibrary" / "core" / "infobase_schema.sql"
_SCHEMA_PY = _REPO_ROOT / "openlibrary" / "core" / "schema.py"
_MIGRATION_SQL = _REPO_ROOT / "scripts" / "migrations" / "0001_create_import_projects.sql"

#: ``import_batch`` is defined in the infobase schema, not ``schema.sql`` (which
#: ``pg_db`` loads), so the routing integration tests create it inline. This is a
#: verbatim copy of the production DDL (``openlibrary/core/infobase_schema.sql``).
_IMPORT_BATCH_DDL = """
CREATE TABLE import_batch (
    id serial primary key,
    name text,
    submitter text,
    project_id integer default null,
    submit_time timestamp without time zone default (current_timestamp at time zone 'utc')
);
"""


_BASE_PROJECT = ImportProject(
    id=1,
    owner="/people/alice",
    name="default",
    batch_cycle_seconds=86400,
    config={},
    current_batch_id=None,
    current_cycle_started=None,
    created=None,
    updated=None,
)


def _sample(**overrides) -> ImportProject:
    return dataclasses.replace(_BASE_PROJECT, **overrides)


@pytest.fixture
def helpers():
    with (
        patch("openlibrary.core.import_projects.fetch_all", new_callable=AsyncMock) as fetch_all,
        patch("openlibrary.core.import_projects.fetch_one", new_callable=AsyncMock) as fetch_one,
        patch("openlibrary.core.import_projects.execute", new_callable=AsyncMock) as execute,
    ):
        yield SimpleNamespace(fetch_all=fetch_all, fetch_one=fetch_one, execute=execute)


# --- Unit tests (no postgres) --------------------------------------------------


@pytest.mark.asyncio
async def test_get(helpers):
    project = _sample()
    helpers.fetch_one.return_value = project

    assert await ImportProjects.get(1) is project

    (query, params), _ = helpers.fetch_one.await_args
    assert query.startswith("SELECT id, owner, name, batch_cycle_seconds, config, current_batch_id, current_cycle_started, created, updated FROM import_projects")
    assert "WHERE id = %(id)s" in query
    assert params == {"id": 1}


@pytest.mark.asyncio
async def test_get_by_owner_and_name(helpers):
    helpers.fetch_one.return_value = None

    assert await ImportProjects.get_by_owner_and_name("/people/alice", "default") is None

    (query, params), _ = helpers.fetch_one.await_args
    assert "WHERE owner = %(owner)s AND name = %(name)s" in query
    assert params == {"owner": "/people/alice", "name": "default"}


@pytest.mark.asyncio
async def test_select_by_owner_orders_newest_first(helpers):
    helpers.fetch_all.return_value = []

    await ImportProjects.select_by_owner("/people/alice")

    (query, params), _ = helpers.fetch_all.await_args
    assert "WHERE owner = %(owner)s" in query
    assert query.rstrip().endswith("ORDER BY id DESC")
    assert params == {"owner": "/people/alice"}


@pytest.mark.asyncio
async def test_select_batches_by_project(helpers):
    helpers.fetch_all.return_value = []

    await ImportProjects.select_batches_by_project(7)

    (query, params), _ = helpers.fetch_all.await_args
    assert query.startswith("SELECT id, name, submitter, project_id, submit_time FROM import_batch")
    assert "WHERE project_id = %(project_id)s" in query
    assert query.rstrip().endswith("ORDER BY id DESC")
    assert params == {"project_id": 7}


@pytest.mark.asyncio
async def test_create_defaults(helpers):
    helpers.fetch_one.return_value = _sample()

    await ImportProjects.create("/people/alice")

    (query, params), _ = helpers.fetch_one.await_args
    assert query.startswith("INSERT INTO import_projects (owner, name, batch_cycle_seconds, config)")
    assert "%(config)s::jsonb" in query
    assert query.rstrip().endswith("RETURNING id, owner, name, batch_cycle_seconds, config, current_batch_id, current_cycle_started, created, updated")
    assert params == {
        "owner": "/people/alice",
        "name": "default",
        "batch_cycle_seconds": 86400,
        "config": "{}",
    }


@pytest.mark.asyncio
async def test_create_serialises_config_as_json(helpers):
    helpers.fetch_one.return_value = _sample(config={"source": "amazon"})

    await ImportProjects.create("/people/alice", name="imports", batch_cycle_seconds=3600, config={"source": "amazon"})

    (_query, params), _ = helpers.fetch_one.await_args
    assert params["name"] == "imports"
    assert params["batch_cycle_seconds"] == 3600
    assert params["config"] == '{"source": "amazon"}'


@pytest.mark.asyncio
async def test_get_or_create_default_returns_existing_without_writing(helpers):
    existing = _sample()
    helpers.fetch_one.return_value = existing

    assert await ImportProjects.get_or_create_default("/people/alice") is existing

    # Found on the first read -> no insert attempted, `updated` not bumped.
    helpers.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_or_create_default_inserts_when_absent(helpers):
    created = _sample()
    # First read: absent. Second read (after insert): the row.
    helpers.fetch_one.side_effect = [None, created]

    assert await ImportProjects.get_or_create_default("/people/alice") is created

    (query, params), _ = helpers.execute.await_args
    assert query.startswith("INSERT INTO import_projects (owner, name) VALUES (%(owner)s, %(name)s)")
    assert "ON CONFLICT (owner, name) DO NOTHING" in query
    assert params == {"owner": "/people/alice", "name": "default"}


@pytest.mark.asyncio
async def test_update_config_sets_only_passed_fields(helpers):
    helpers.fetch_one.return_value = _sample(batch_cycle_seconds=3600)

    await ImportProjects.update_config(1, batch_cycle_seconds=3600)

    (query, params), _ = helpers.fetch_one.await_args
    assert "batch_cycle_seconds = %(batch_cycle_seconds)s" in query
    assert "config =" not in query  # config untouched when not passed
    assert "updated = (current_timestamp at time zone 'utc')" in query
    assert query.rstrip().endswith("RETURNING id, owner, name, batch_cycle_seconds, config, current_batch_id, current_cycle_started, created, updated")
    assert params == {"id": 1, "batch_cycle_seconds": 3600}


@pytest.mark.asyncio
async def test_update_config_both_fields(helpers):
    helpers.fetch_one.return_value = _sample()

    await ImportProjects.update_config(1, batch_cycle_seconds=7200, config={"x": 1})

    (query, params), _ = helpers.fetch_one.await_args
    assert "batch_cycle_seconds = %(batch_cycle_seconds)s" in query
    assert "config = %(config)s::jsonb" in query
    assert params == {"id": 1, "batch_cycle_seconds": 7200, "config": '{"x": 1}'}


@pytest.mark.asyncio
async def test_update_config_renames(helpers):
    helpers.fetch_one.return_value = _sample(name="imports")

    await ImportProjects.update_config(1, name="imports")

    (query, params), _ = helpers.fetch_one.await_args
    assert "name = %(name)s" in query
    assert "batch_cycle_seconds =" not in query  # cycle untouched when not passed
    assert params == {"id": 1, "name": "imports"}


@pytest.mark.asyncio
async def test_update_config_requires_a_field(helpers):
    with pytest.raises(ValueError, match="at least one"):
        await ImportProjects.update_config(1)

    helpers.fetch_one.assert_not_awaited()


# --- Migration drift guard -----------------------------------------------------


def _canonical_create_table() -> str:
    """The ``CREATE TABLE import_projects (...)`` block from schema.sql, normalised."""
    text = _SCHEMA_SQL.read_text()
    match = re.search(r"CREATE TABLE import_projects \((.*?)\);", text, re.DOTALL)
    assert match, "import_projects CREATE TABLE not found in schema.sql"
    return _normalise(match.group(1))


def _normalise(sql: str) -> str:
    """Collapse whitespace so formatting differences don't trip the drift check."""
    return re.sub(r"\s+", " ", sql).strip()


class TestMigrationDrift:
    def test_migration_table_matches_schema_sql(self):
        """The migration's column definitions must match schema.sql verbatim.

        The migration adds ``IF NOT EXISTS`` for idempotency; aside from that the
        column/constraint body must be identical, so an operator-run database and
        a fresh init get the same table.
        """
        migration = _MIGRATION_SQL.read_text()
        match = re.search(r"CREATE TABLE IF NOT EXISTS import_projects \((.*?)\);", migration, re.DOTALL)
        assert match, "import_projects CREATE TABLE IF NOT EXISTS not found in the migration"
        assert _normalise(match.group(1)) == _canonical_create_table()

    def test_migration_is_reversible_and_idempotent(self):
        migration = _MIGRATION_SQL.read_text()
        assert "CREATE TABLE IF NOT EXISTS import_projects" in migration
        assert "CREATE INDEX IF NOT EXISTS import_projects_owner" in migration
        # Reverse (undo) path is documented for the operator.
        assert "DROP TABLE IF EXISTS import_projects" in migration

    def test_import_batch_project_id_present_everywhere(self):
        """The reverse-link column must be in the migration AND both canonical
        import_batch DDLs (infobase_schema.sql + schema.py), or an operator-run DB
        and a fresh init would disagree on import_batch's shape.
        """
        migration = _MIGRATION_SQL.read_text()
        assert "ALTER TABLE import_batch ADD COLUMN IF NOT EXISTS project_id" in migration
        assert "ALTER TABLE import_batch DROP COLUMN IF EXISTS project_id" in migration  # reversible
        # Canonical copies both declare the column.
        assert "project_id integer default null" in _INFOBASE_SCHEMA_SQL.read_text()
        assert "project_id integer default null" in _SCHEMA_PY.read_text()


# --- Integration tests (real postgres) -----------------------------------------


@pytest.mark.integration
class TestImportProjectsIntegration:
    @pytest.mark.asyncio
    async def test_create_and_get(self, pg_db):
        created = await ImportProjects.create("/people/alice", config={"k": "v"})
        assert created.owner == "/people/alice"
        assert created.name == "default"
        assert created.batch_cycle_seconds == 86400
        assert created.config == {"k": "v"}  # jsonb decodes back to a dict
        assert created.created is not None

        fetched = await ImportProjects.get(created.id)
        assert fetched == created

    @pytest.mark.asyncio
    async def test_get_missing_returns_none(self, pg_db):
        assert await ImportProjects.get(999) is None

    @pytest.mark.asyncio
    async def test_get_or_create_default_is_idempotent(self, pg_db):
        first = await ImportProjects.get_or_create_default("/people/bob")
        second = await ImportProjects.get_or_create_default("/people/bob")
        assert first.id == second.id
        assert first.name == "default"
        assert len(await ImportProjects.select_by_owner("/people/bob")) == 1

    @pytest.mark.asyncio
    async def test_select_by_owner_scopes_to_owner(self, pg_db):
        await ImportProjects.create("/people/alice", name="default")
        await ImportProjects.create("/people/alice", name="imports")
        await ImportProjects.create("/people/bob", name="default")

        alice = await ImportProjects.select_by_owner("/people/alice")
        assert {p.name for p in alice} == {"default", "imports"}
        assert len(await ImportProjects.select_by_owner("/people/bob")) == 1

    @pytest.mark.asyncio
    async def test_update_config_reconfigures_cycle(self, pg_db):
        project = await ImportProjects.create("/people/alice")
        updated = await ImportProjects.update_config(project.id, batch_cycle_seconds=3600, config={"mode": "fast"})
        assert updated is not None
        assert updated.batch_cycle_seconds == 3600
        assert updated.config == {"mode": "fast"}
        # Persisted.
        assert (await ImportProjects.get(project.id)).batch_cycle_seconds == 3600

    @pytest.mark.asyncio
    async def test_update_config_renames_project(self, pg_db):
        project = await ImportProjects.create("/people/alice")
        updated = await ImportProjects.update_config(project.id, name="imports")
        assert updated is not None
        assert updated.name == "imports"
        assert (await ImportProjects.get(project.id)).name == "imports"

    @pytest.mark.asyncio
    async def test_update_config_rename_collision_raises(self, pg_db):
        await ImportProjects.create("/people/alice", name="default")
        other = await ImportProjects.create("/people/alice", name="imports")
        # Renaming to a name the owner already uses violates UNIQUE (owner, name).
        with pytest.raises(UniqueViolation):
            await ImportProjects.update_config(other.id, name="default")

    @pytest.mark.asyncio
    async def test_update_config_missing_project_returns_none(self, pg_db):
        assert await ImportProjects.update_config(999, batch_cycle_seconds=10) is None


@pytest.mark.integration
class TestResolveCurrentBatchIntegration:
    """The default-project routing behaviour that fixes Batch proliferation."""

    @staticmethod
    async def _make_mint(calls: list[int]):
        """A ``mint_batch`` that inserts an import_batch row on the txn connection."""

        async def mint(project, conn):
            cur = await conn.execute(
                "INSERT INTO import_batch (name, submitter) VALUES (%(name)s, %(submitter)s) RETURNING id",
                {"name": f"project:{project.id}:{len(calls)}", "submitter": project.owner},
            )
            row = await cur.fetchone()
            calls.append(row["id"])
            return row["id"]

        return mint

    @pytest.mark.asyncio
    async def test_first_submit_auto_creates_project_and_batch(self, pg_db):
        await async_execute(_IMPORT_BATCH_DDL)
        calls: list[int] = []
        mint = await self._make_mint(calls)

        batch_id, project = await ImportProjects.resolve_current_batch("/people/alice", mint)

        assert project.name == "default"
        assert project.current_batch_id == batch_id
        assert project.current_cycle_started is not None
        assert calls == [batch_id]  # exactly one Batch minted

        # Reverse link stamped: the Batch carries its project_id.
        batches = await ImportProjects.select_batches_by_project(project.id)
        assert [b["id"] for b in batches] == [batch_id]
        assert batches[0]["project_id"] == project.id

    @pytest.mark.asyncio
    async def test_same_cycle_submits_join_the_same_batch(self, pg_db):
        await async_execute(_IMPORT_BATCH_DDL)
        calls: list[int] = []
        mint = await self._make_mint(calls)

        batch_1, _ = await ImportProjects.resolve_current_batch("/people/alice", mint)
        batch_2, _ = await ImportProjects.resolve_current_batch("/people/alice", mint)
        batch_3, _ = await ImportProjects.resolve_current_batch("/people/alice", mint)

        assert batch_1 == batch_2 == batch_3  # no proliferation within the cycle
        assert calls == [batch_1]  # only the first submit minted a Batch

    @pytest.mark.asyncio
    async def test_next_cycle_opens_a_new_batch(self, pg_db):
        await async_execute(_IMPORT_BATCH_DDL)
        calls: list[int] = []
        mint = await self._make_mint(calls)

        batch_1, project = await ImportProjects.resolve_current_batch("/people/alice", mint)

        # Age the cycle past its window by moving the cycle start into the past.
        await async_execute(
            "UPDATE import_projects SET current_cycle_started ="
            " (current_timestamp at time zone 'utc') - make_interval(secs => batch_cycle_seconds + 1)"
            " WHERE id = %(id)s",
            {"id": project.id},
        )

        batch_2, project_2 = await ImportProjects.resolve_current_batch("/people/alice", mint)

        assert batch_2 != batch_1  # a new cycle opened a new Batch
        assert project_2.current_batch_id == batch_2
        assert calls == [batch_1, batch_2]

        # History enumeration: BOTH batches are discoverable via the reverse link,
        # even though the pointer now only names the current (second) Batch.
        history = await ImportProjects.select_batches_by_project(project.id)
        assert [b["id"] for b in history] == [batch_2, batch_1]  # newest first
        assert all(b["project_id"] == project.id for b in history)

    @pytest.mark.asyncio
    async def test_short_cycle_opens_a_new_batch_each_submit(self, pg_db):
        await async_execute(_IMPORT_BATCH_DDL)
        # A zero-second cycle is always elapsed -> every submit opens a new Batch.
        project = await ImportProjects.create("/people/alice", batch_cycle_seconds=0)
        assert project.name == "default"
        calls: list[int] = []
        mint = await self._make_mint(calls)

        batch_1, _ = await ImportProjects.resolve_current_batch("/people/alice", mint)
        batch_2, _ = await ImportProjects.resolve_current_batch("/people/alice", mint)

        assert batch_1 != batch_2
        assert calls == [batch_1, batch_2]

    @pytest.mark.asyncio
    async def test_explicit_different_owners_do_not_share_a_batch(self, pg_db):
        await async_execute(_IMPORT_BATCH_DDL)
        calls: list[int] = []
        mint = await self._make_mint(calls)

        alice_batch, _ = await ImportProjects.resolve_current_batch("/people/alice", mint)
        bob_batch, _ = await ImportProjects.resolve_current_batch("/people/bob", mint)

        assert alice_batch != bob_batch
