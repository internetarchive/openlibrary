"""Postgres fixture for the patron-rename integration tests.

The rename primitive and edit-count span both schema files -- the app tables in
``schema.sql`` plus ``transaction``/``import_batch``/``import_item`` in
``infobase_schema.sql`` -- so this ``pg_proc`` loads both, unlike the core
conftest's schema.sql-only one.
"""

from __future__ import annotations

import time as _time

_real_sleep = _time.sleep

from pathlib import Path
from uuid import uuid4

import pytest_asyncio
import web
from pytest_postgresql import factories
from pytest_postgresql.janitor import DatabaseJanitor

from openlibrary.core import async_db

_CORE = Path(__file__).resolve().parents[3] / "core"
pg_proc = factories.postgresql_proc(load=[_CORE / "schema.sql", _CORE / "infobase_schema.sql"])


@pytest_asyncio.fixture
async def pg_db(pg_proc, monkeypatch):
    """Fresh postgres per test, with ``web.config.db_parameters`` pointed at it."""
    monkeypatch.setattr("time.sleep", _real_sleep)

    dbname = f"test_{uuid4().hex[:8]}"
    with DatabaseJanitor(
        user=pg_proc.user,
        host=pg_proc.host,
        port=pg_proc.port,
        dbname=dbname,
        password=pg_proc.password,
        template_dbname=pg_proc.template_dbname,
    ):
        monkeypatch.setitem(
            web.config,
            "db_parameters",
            {
                "dbn": "postgres",
                "db": dbname,
                "user": pg_proc.user,
                "pw": pg_proc.password or "",
                "host": pg_proc.host,
                "port": pg_proc.port,
            },
        )
        with async_db._entries_lock:
            async_db._entries.clear()
        try:
            yield
        finally:
            await async_db.close_pool()
            with async_db._entries_lock:
                async_db._entries.clear()
