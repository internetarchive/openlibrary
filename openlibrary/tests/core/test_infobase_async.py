import pytest

from openlibrary.core import infobase_async


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    [
        {"type": "/type/edition"},
        {"isbn_": "1234567890"},
        {"type": "/type/edition", "isbn_": "1234567890", "limit": "abc"},
        {"type": "/type/edition", "key": "/books/OL1M"},
        {"type": "/type/edition", "title~": "foo*"},
        {"type": "/type/edition", "works.key": "/works/OL1W"},
        {"type": "/type/edition", "isbn_": None},
        {"type": "/type/edition", "isbn_": ["1", "2"]},
    ],
)
async def test_unsupported_queries_raise_before_touching_the_db(query, monkeypatch):
    async def no_db(*args, **kwargs):
        raise AssertionError("should not query the database")

    monkeypatch.setattr(infobase_async, "fetch_val", no_db)
    monkeypatch.setattr(infobase_async, "fetch_all", no_db)
    monkeypatch.setitem(infobase_async._type_ids, "/type/edition", 1)
    monkeypatch.setitem(infobase_async._type_datatypes, "/type/edition", {})

    with pytest.raises(infobase_async.UnsupportedQuery):
        await infobase_async.things(query)


@pytest.mark.asyncio
async def test_latest_data_of_type_decodes_each_row(monkeypatch):
    calls = []

    async def fetch_all(query, params):
        calls.append(params)
        return [{"data": '{"key": "/languages/eng", "name": "English"}'}]

    monkeypatch.setattr(infobase_async, "fetch_all", fetch_all)
    monkeypatch.setitem(infobase_async._type_ids, "/type/language", 7)

    assert await infobase_async.latest_data_of_type("/type/language", limit=5) == [{"key": "/languages/eng", "name": "English"}]
    assert calls == [{"type_id": 7, "limit": 5}]


@pytest.mark.asyncio
async def test_latest_data_of_an_unknown_type_is_empty(monkeypatch):
    async def no_type(*args, **kwargs):
        return None

    monkeypatch.setattr(infobase_async, "fetch_val", no_type)
    monkeypatch.delitem(infobase_async._type_ids, "/type/nothing", raising=False)

    assert await infobase_async.latest_data_of_type("/type/nothing") == []
