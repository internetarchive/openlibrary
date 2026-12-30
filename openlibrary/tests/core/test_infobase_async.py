import asyncio
import json
from datetime import datetime

import pytest

from openlibrary.core import async_cache, cache, infobase_async, infobase_cache
from openlibrary.settings import get_settings

WORK = {"key": "/works/OL1W", "type": {"key": "/type/work"}, "title": "In the database", "subjects": [{"key": "/a/OL1A"}]}
LIST = {"key": "/people/a/lists/OL1L", "type": {"key": "/type/list"}}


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
        {"type": "/type/edition", "isbn_": ["1", 2]},
        {"type": "/type/edition", "works": ["/works/OL1W"]},
    ],
)
async def test_unsupported_queries_raise_before_touching_the_db(query, monkeypatch):
    async def no_db(*args, **kwargs):
        raise AssertionError("should not query the database")

    monkeypatch.setattr(infobase_async, "fetch_val", no_db)
    monkeypatch.setattr(infobase_async, "fetch_all", no_db)
    monkeypatch.setitem(infobase_async._type_ids, "/type/edition", 1)
    monkeypatch.setitem(infobase_async._type_datatypes, "/type/edition", {"works": "ref"})

    with pytest.raises(infobase_async.UnsupportedQuery):
        await infobase_async.things(query)


@pytest.mark.asyncio
async def test_a_list_matches_any_of_its_values(monkeypatch):
    async def fetch_all(query, params):
        assert "d0.value = ANY(%(value0)s)" in query
        assert params == {"type_id": 1, "limit": 1000, "key_id0": 5, "value0": ["ia1", "ia2"]}
        return [{"key": "/books/OL1M"}]

    monkeypatch.setattr(infobase_async, "fetch_all", fetch_all)
    monkeypatch.setitem(infobase_async._type_ids, "/type/edition", 1)
    monkeypatch.setitem(infobase_async._type_datatypes, "/type/edition", {})
    monkeypatch.setitem(infobase_async._property_ids, (1, "ocaid"), 5)

    assert await infobase_async.things({"type": "/type/edition", "ocaid": ["ia1", "ia2"], "limit": 1000}) == ["/books/OL1M"]


@pytest.mark.asyncio
async def test_get_last_modified_reads_every_key_in_one_query(monkeypatch):
    saved = datetime(2020, 1, 2)
    asked = []

    async def fetch_all(sql, params):
        assert "SELECT key, last_modified FROM thing WHERE key = ANY(%(keys)s)" in sql
        asked.append(params)
        return [{"key": "/works/OL1W", "last_modified": saved}]

    monkeypatch.setattr(infobase_async, "fetch_all", fetch_all)

    assert await infobase_async.get_last_modified(iter(["/works/OL1W", "/works/OL2W"])) == {"/works/OL1W": saved}
    assert asked == [{"keys": ["/works/OL1W", "/works/OL2W"]}]


@pytest.mark.asyncio
async def test_get_referrers_groups_one_querys_rows_by_the_key_they_refer_to(monkeypatch):
    monkeypatch.setitem(infobase_async._type_ids, "/type/work", 1)
    monkeypatch.setitem(infobase_async._property_ids, (1, "series.series"), 7)
    asked = []

    async def fetch_all(sql, params):
        asked.append(params)
        return [
            {"target": target, "key": key} for target, key in [("/series/OL1L", "/works/OL1W"), ("/series/OL2L", "/works/OL1W"), ("/series/OL1L", "/works/OL2W")]
        ]

    monkeypatch.setattr(infobase_async, "fetch_all", fetch_all)

    keys = ["/series/OL1L", "/series/OL2L", "/series/OL3L"]
    assert await infobase_async.get_referrers(keys, "/type/work", "series.series", 100) == {
        "/series/OL1L": ["/works/OL1W", "/works/OL2W"],
        "/series/OL2L": ["/works/OL1W"],
    }
    assert await infobase_async.get_referrers([], "/type/work", "series.series", 100) == {}
    assert asked == [{"keys": keys, "key_id": 7, "type_id": 1, "limit": 100}]


@pytest.mark.asyncio
async def test_get_revisions_reads_them_all_in_one_query(monkeypatch):
    calls = []

    async def fetch_all(query, params):
        calls.append(params)
        return [{"key": WORK["key"], "revision": 2, "data": json.dumps(WORK)}]

    monkeypatch.setattr(infobase_async, "fetch_all", fetch_all)

    assert await infobase_async.get_revisions([(WORK["key"], -1), (WORK["key"], 2**31)]) == {}
    assert await infobase_async.get_revisions([(WORK["key"], 2), (WORK["key"], 9)]) == {(WORK["key"], 2): {**WORK, "subjects": [{"key": "/authors/OL1A"}]}}
    assert calls == [{"keys": [WORK["key"], WORK["key"]], "revisions": [2, 9]}]


@pytest.mark.asyncio
async def test_get_versions_clamps_the_page(monkeypatch):
    calls = []

    async def fetch_all(query, params):
        calls.append(params)
        return []

    monkeypatch.setattr(infobase_async, "fetch_all", fetch_all)
    monkeypatch.setattr(infobase_async.config, "infobase", {}, raising=False)

    await infobase_async.get_versions("/works/OL1W", "/people/x", offset=-5, limit=5000)
    await infobase_async.get_versions("/works/OL1W")

    assert calls == [
        {"key": "/works/OL1W", "author": "/people/x", "offset": 0, "limit": 1000},
        {"key": "/works/OL1W", "author": None, "offset": 0, "limit": 20},
    ]


@pytest.mark.asyncio
async def test_latest_data_of_type_decodes_each_row(monkeypatch):
    calls = []

    async def fetch_all(query, params):
        calls.append(params)
        return [{"key": "/languages/eng", "data": '{"key": "/l/eng", "name": "English"}'}]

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


@pytest.fixture
def to_valkey(monkeypatch):
    monkeypatch.setattr(get_settings(), "infobase_cache_to_valkey", True)
    monkeypatch.setattr(get_settings(), "async_cache_url", "redis://ol-valkey:6379/")


@pytest.fixture
def queried(monkeypatch):
    """The keys each database query asked for. The database holds WORK and LIST."""
    asked = []

    async def fetch_all(query, params):
        asked.append(params["keys"])
        return [{"key": doc["key"], "data": json.dumps(doc)} for doc in (WORK, LIST) if doc["key"] in params["keys"]]

    monkeypatch.setattr(infobase_async, "fetch_all", fetch_all)
    return asked


@pytest.mark.asyncio
@pytest.mark.usefixtures("to_valkey")
async def test_the_serving_loop_reads_valkey_then_the_database_for_misses(monkeypatch, queried):
    monkeypatch.setattr(async_cache, "_valkey_loop", asyncio.get_running_loop())
    cached = {**WORK, "title": "In Valkey"}
    await cache.valkey_cache.serving_backend.set(infobase_cache.KEY_PREFIX + WORK["key"], infobase_cache._compressor.compress(json.dumps(cached)))

    docs = await infobase_async.get_many([WORK["key"], LIST["key"], "/works/OL2W"])
    assert docs == {WORK["key"]: {**cached, "subjects": [{"key": "/authors/OL1A"}]}, LIST["key"]: LIST}
    assert queried == [[LIST["key"], "/works/OL2W"]]


@pytest.mark.asyncio
@pytest.mark.usefixtures("to_valkey")
async def test_another_loop_reads_the_database(queried):
    assert await infobase_async.get(WORK["key"]) == {**WORK, "subjects": [{"key": "/authors/OL1A"}]}
    assert await infobase_async.get("/works/OL2W") is None
    assert queried == [[WORK["key"]], ["/works/OL2W"]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("use_bot_column", "use_machine_comment", "bot", "machine_comment"),
    [(None, None, True, False), (False, True, False, True)],
)
async def test_get_versions_columns_follow_the_settings(monkeypatch, use_bot_column, use_machine_comment, bot, machine_comment):
    queries = []

    async def fetch_all(query, params):
        queries.append(query)
        return []

    monkeypatch.setattr(infobase_async, "fetch_all", fetch_all)
    flags = {k: v for k, v in {"use_bot_column": use_bot_column, "use_machine_comment": use_machine_comment}.items() if v is not None}
    monkeypatch.setattr(infobase_async.config, "infobase", flags, raising=False)

    await infobase_async.get_versions("/works/OL1W")

    assert ("transaction.bot" in queries[0]) is bot
    assert ("version.machine_comment" in queries[0]) is machine_comment
    assert "ip" not in queries[0].split("FROM")[0].replace("transaction.", " ").split()
