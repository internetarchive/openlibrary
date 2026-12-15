"""The BookWorm/v2 second-database seam, against a real postgres (see conftest.py).

Proves, end to end, that v2 tables are reached through a pool and DSN distinct
from the main Open Library database, that a round-trip write+read works through
the seam, and that the boundary holds: a v2 row references a Catalog key as a
plain string, with the table living in a separate database that the main pool
cannot join to.
"""

from __future__ import annotations

from uuid import uuid4

import psycopg
import pytest
import web
from pytest_postgresql.janitor import DatabaseJanitor

from openlibrary.core import async_db
from openlibrary.core.bookworm.patch_demo import add_patch, get_patch

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.usefixtures("pg_db")]

_SCHEMA = (async_db.__file__.rsplit("/", 1)[0]) + "/bookworm/schema.sql"


@pytest.fixture
def bookworm_db(pg_proc, monkeypatch):
    """A second database in the same cluster as ``pg_db``, with the v2 schema.

    Points ``web.config.bookworm_db_parameters`` at it, so production code
    routes the ``bookworm`` pool here while ``pg_db`` owns the main pool.
    """
    dbname = f"bookworm_{uuid4().hex[:8]}"
    with (
        open(_SCHEMA) as schema_file,
        DatabaseJanitor(
            user=pg_proc.user,
            host=pg_proc.host,
            port=pg_proc.port,
            dbname=dbname,
            password=pg_proc.password,
            template_dbname=pg_proc.template_dbname,
        ),
    ):
        dsn = {
            "dbn": "postgres",
            "db": dbname,
            "user": pg_proc.user,
            "pw": pg_proc.password or "",
            "host": pg_proc.host,
            "port": pg_proc.port,
        }
        with psycopg.connect(dbname=dbname, user=pg_proc.user, password=pg_proc.password or "", host=pg_proc.host, port=pg_proc.port, autocommit=True) as conn:
            conn.execute(schema_file.read())
        monkeypatch.setitem(web.config, "bookworm_db_parameters", dsn)
        yield dbname


async def test_main_and_bookworm_use_distinct_pools_and_dsns(bookworm_db):
    main_pool = await async_db._pool_for_loop(async_db.MAIN)
    bookworm_pool = await async_db._pool_for_loop(async_db.BOOKWORM)

    assert main_pool is not None
    assert bookworm_pool is not None
    assert main_pool is not bookworm_pool
    # Distinct DSNs: the two pools target different databases on the same cluster.
    assert main_pool.kwargs["dbname"] != bookworm_pool.kwargs["dbname"]
    assert bookworm_pool.kwargs["dbname"] == bookworm_db


async def test_round_trip_write_and_read_through_the_seam(bookworm_db):
    patch_id = await add_patch(
        schema_id="https://openlibrary.org/schemata/ops/create.work.json",
        record={"title": "A Second-Database Proof"},
        catalog_key="/works/OL1W",
    )
    patch = await get_patch(patch_id)

    assert patch is not None
    assert patch.schema_id == "https://openlibrary.org/schemata/ops/create.work.json"
    assert patch.record == {"title": "A Second-Database Proof"}


async def test_catalog_reference_is_a_plain_key_string(bookworm_db):
    patch_id = await add_patch(
        schema_id="https://openlibrary.org/schemata/ops/edit.work.json",
        record={"set": {"title": "Edited"}},
        catalog_key="/works/OL42W",
    )
    patch = await get_patch(patch_id)

    assert patch is not None
    # The Catalog reference is stored verbatim as a string, not resolved via an FK.
    assert patch.catalog_key == "/works/OL42W"


async def test_boundary_v2_table_is_absent_from_the_main_database(bookworm_db):
    # The `patch` table exists only in the bookworm database. The main pool
    # cannot see it, so no cross-database join or FK to the Catalog is possible.
    assert await async_db.fetch_val("SELECT to_regclass('patch')", db=async_db.MAIN) is None
    assert await async_db.fetch_val("SELECT to_regclass('patch')", db=async_db.BOOKWORM) is not None
