import pytest
from cashews import Cache

from openlibrary.coverstore import config, oldb, utils


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(utils, "OL_CACHE_PATH", str(tmp_path))
    monkeypatch.setattr(utils, "ol_cache", Cache())
    monkeypatch.setattr(utils, "_ol_cache_ready", False)
    monkeypatch.setattr(oldb, "is_supported", lambda: True)
    monkeypatch.setattr(config, "lookup_disk_cache", True, raising=False)
    return utils.get_ol_cache()


@pytest.mark.asyncio
async def test_ol_get_is_cached(cache, monkeypatch):
    calls = []
    monkeypatch.setattr(oldb, "get", lambda key: calls.append(key) or {"key": key})
    assert await utils.ol_get("/books/OL1M") == {"key": "/books/OL1M"}
    assert await utils.ol_get("/books/OL1M") == {"key": "/books/OL1M"}
    assert calls == ["/books/OL1M"]


@pytest.mark.asyncio
async def test_ol_get_none_is_not_cached(cache, monkeypatch):
    calls = []
    monkeypatch.setattr(oldb, "get", calls.append)
    assert await utils.ol_get("/books/OL1M") is None
    assert await utils.ol_get("/books/OL1M") is None
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_ol_things_is_cached(cache, monkeypatch):
    calls = []
    monkeypatch.setattr(oldb, "query", lambda key, value: calls.append(value) or ["/books/OL1M"])
    assert await utils.ol_things("isbn_13", "9780000000002") == ["/books/OL1M"]
    assert await utils.ol_things("isbn_13", "9780000000002") == ["/books/OL1M"]
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_ol_things_empty_is_not_cached(cache, monkeypatch):
    calls = []
    monkeypatch.setattr(oldb, "query", lambda key, value: calls.append(value) or [])
    assert await utils.ol_things("isbn_13", "9780000000002") == []
    assert await utils.ol_things("isbn_13", "9780000000002") == []
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_falls_back_to_memory_cache(tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("")
    monkeypatch.setattr(utils, "OL_CACHE_PATH", str(blocker / "cache"))
    monkeypatch.setattr(utils, "ol_cache", Cache())
    monkeypatch.setattr(utils, "_ol_cache_ready", False)
    monkeypatch.setattr(oldb, "is_supported", lambda: True)
    monkeypatch.setattr(config, "lookup_disk_cache", True, raising=False)
    monkeypatch.setattr(oldb, "get", lambda key: {"key": key})
    assert await utils.ol_get("/books/OL1M") == {"key": "/books/OL1M"}
    assert await utils.ol_get("/books/OL1M") == {"key": "/books/OL1M"}


@pytest.mark.asyncio
async def test_disabled_goes_straight_through(tmp_path, monkeypatch):
    monkeypatch.setattr(utils, "OL_CACHE_PATH", str(tmp_path / "cache"))
    monkeypatch.setattr(utils, "_ol_cache_ready", False)
    monkeypatch.setattr(oldb, "is_supported", lambda: True)
    monkeypatch.setattr(config, "lookup_disk_cache", False, raising=False)
    calls = []
    monkeypatch.setattr(oldb, "get", lambda key: calls.append(key) or {"key": key})
    monkeypatch.setattr(oldb, "query", lambda key, value: calls.append(value) or ["/books/OL1M"])
    await utils.ol_get("/books/OL1M")
    await utils.ol_get("/books/OL1M")
    await utils.ol_things("isbn_13", "1")
    await utils.ol_things("isbn_13", "1")
    assert len(calls) == 4
    assert not (tmp_path / "cache").exists()
    assert not utils._ol_cache_ready


@pytest.mark.asyncio
async def test_broken_cache_falls_through_to_lookup(monkeypatch):
    class BrokenCache:
        async def get(self, *args, **kwargs):
            raise OSError("disk full")

        async def set(self, *args, **kwargs):
            raise OSError("disk full")

    monkeypatch.setattr(utils, "get_ol_cache", BrokenCache)
    monkeypatch.setattr(utils, "lookup_disk_cache_enabled", lambda: True)

    async def fake_ol_get(olkey):
        return {"key": olkey}

    monkeypatch.setattr(utils, "_ol_get", fake_ol_get)
    assert await utils.ol_get("/books/OL1M") == {"key": "/books/OL1M"}
