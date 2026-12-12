from unittest.mock import AsyncMock, patch

import pytest

from openlibrary.core import admin, async_cache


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
