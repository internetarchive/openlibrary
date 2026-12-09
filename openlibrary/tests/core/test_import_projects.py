"""Unit and integration tests for the async ``import_projects`` model (#14961).

A few behaviour units patch the ``async_db`` helpers; the methods are otherwise
proved against real postgres in the ``Test*Integration`` classes via the ``pg_db``
fixture. See ``docs/core/database.md`` for the pattern.
"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from psycopg.errors import UniqueViolation

from openlibrary.core.async_db import execute as async_execute
from openlibrary.core.imports.projects import ImportProject, ImportProjects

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
        patch("openlibrary.core.imports.projects.fetch_all", new_callable=AsyncMock) as fetch_all,
        patch("openlibrary.core.imports.projects.fetch_one", new_callable=AsyncMock) as fetch_one,
        patch("openlibrary.core.imports.projects.execute", new_callable=AsyncMock) as execute,
    ):
        yield SimpleNamespace(fetch_all=fetch_all, fetch_one=fetch_one, execute=execute)


# --- Unit tests (no postgres) --------------------------------------------------
# Behaviour the integration class can't isolate; query-text change-detectors are
# dropped in favour of the real-pg Test*Integration classes below.


@pytest.mark.asyncio
async def test_create_serialises_config_as_json(helpers):
    """A ``config`` dict is serialised to a JSON string for the ``::jsonb`` cast (psycopg3 has no dict adapter)."""
    helpers.fetch_one.return_value = _sample(config={"source": "amazon"})

    await ImportProjects.create("/people/alice", name="imports", batch_cycle_seconds=3600, config={"source": "amazon"})

    (_query, params), _ = helpers.fetch_one.await_args
    assert params["config"] == '{"source": "amazon"}'


@pytest.mark.asyncio
async def test_get_or_create_default_returns_existing_without_writing(helpers):
    existing = _sample()
    helpers.fetch_one.return_value = existing

    assert await ImportProjects.get_or_create_default("/people/alice") is existing

    # Found on the first read -> no insert attempted, `updated` not bumped.
    helpers.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_update_config_requires_a_field(helpers):
    with pytest.raises(ValueError, match="at least one"):
        await ImportProjects.update_config(1)

    helpers.fetch_one.assert_not_awaited()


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
