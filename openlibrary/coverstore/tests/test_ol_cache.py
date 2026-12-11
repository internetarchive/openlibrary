import pytest

from openlibrary.coverstore import config, oldb, utils


@pytest.fixture
def lookups(monkeypatch):
    calls = []
    monkeypatch.setattr(oldb, "is_supported", lambda: True)
    monkeypatch.setattr(oldb, "get", lambda key: calls.append(key) or {"key": key})
    monkeypatch.setattr(oldb, "query", lambda key, value: calls.append(value) or [])
    utils.ol_cache.setup("mem://")
    monkeypatch.setattr(utils, "setup_ol_cache", lambda: None)
    return calls


@pytest.mark.asyncio
async def test_results_are_cached_when_enabled(lookups, monkeypatch):
    monkeypatch.setattr(config, "lookup_disk_cache", True, raising=False)
    await utils.ol_get("/books/OL1M")
    await utils.ol_get("/books/OL1M")
    assert lookups == ["/books/OL1M"]


@pytest.mark.asyncio
async def test_empty_results_are_not_cached(lookups, monkeypatch):
    monkeypatch.setattr(config, "lookup_disk_cache", True, raising=False)
    assert await utils.ol_things("isbn_13", "1") == []
    assert await utils.ol_things("isbn_13", "1") == []
    assert lookups == ["1", "1"]


@pytest.mark.asyncio
async def test_disabled_goes_straight_through(lookups, monkeypatch):
    monkeypatch.setattr(config, "lookup_disk_cache", False, raising=False)
    await utils.ol_get("/books/OL1M")
    await utils.ol_get("/books/OL1M")
    assert lookups == ["/books/OL1M"] * 2
