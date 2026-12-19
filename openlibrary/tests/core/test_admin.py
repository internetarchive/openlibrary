from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from openlibrary.core import admin, async_cache, async_db


@pytest.mark.asyncio
async def test_get_unique_logins_since_is_cached_per_argument():
    await async_cache.cache.clear()
    with patch.object(admin, "fetch_val", AsyncMock(side_effect=[5, 7, None])) as fetch_val:
        assert await admin.get_unique_logins_since() == 5
        assert await admin.get_unique_logins_since() == 5
        assert fetch_val.await_count == 1

        assert await admin.get_unique_logins_since(7) == 7
        assert await admin.get_unique_logins_since(since_days=1) == 0
        assert fetch_val.await_count == 3


@pytest.fixture
def store_ddl():
    # The store table belongs to Infobase, outside pg_db's feature schema.
    schema = (Path(__file__).resolve().parents[2] / "core" / "infobase_schema.sql").read_text()
    start = schema.index("create table store (")
    return schema[start : schema.index("\n);", start) + len("\n);")]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_read_count_docs_by_day(pg_db, store_ddl):
    await async_db.execute(store_ddl)
    today = datetime.now(UTC).date()
    earlier = today - timedelta(days=2)
    await async_db.execute(
        """INSERT INTO store (id, key, json) VALUES
            (2, %(today)s, '{"book_edits": 0}'),
            (1, %(earlier)s, '{"initiatives": {"test": {"open": 4}}}'),
            (3, %(old)s, '{}'),
            (4, %(future)s, '{}'),
            (5, 'unrelated', '{}')""",
        {
            "today": f"counts-{today}",
            "earlier": f"counts-{earlier}",
            "old": f"counts-{today - timedelta(days=3)}",
            "future": f"counts-{today + timedelta(days=1)}",
        },
    )
    docs = await admin.read_count_docs_by_day(3)
    assert list(docs) == [str(earlier), str(today)]
    assert docs == {
        str(earlier): {"initiatives": {"test": {"open": 4}}, "_key": f"counts-{earlier}", "_rev": "1"},
        str(today): {"book_edits": 0, "_key": f"counts-{today}", "_rev": "2"},
    }
