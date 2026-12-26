import asyncio
import copy

import pytest

from openlibrary.plugins.books import readlinks


@pytest.mark.parametrize(
    ("collections", "options", "expected"),
    [
        (["inlibrary"], {}, "lendable"),
        (["printdisabled"], {}, "restricted"),
        (["some other collection"], {}, "full access"),
    ],
)
def test_get_item_status(collections, options, expected, mock_site):
    read_processor = readlinks.ReadProcessor(options=options)
    status = read_processor.get_item_status("ekey", "iaid", collections)
    assert status == expected


@pytest.mark.parametrize(
    ("checked_out_ocaids", "expected"),
    [
        ({"iaid"}, "checked out"),
        (frozenset(), "lendable"),
    ],
)
def test_get_item_status_checked_out(checked_out_ocaids, expected, mock_site):
    read_processor = readlinks.ReadProcessor(options={})
    read_processor.checked_out_ocaids = checked_out_ocaids
    collections = ["inlibrary"]
    status = read_processor.get_item_status("ekey", "iaid", collections)
    assert status == expected


def _get_items(collection, publish_dates):
    """The Read API's items for a work with one scanned edition per publish date."""
    processor = readlinks.ReadProcessor({"no_data": True})
    processor.docs = {"olid:OL1M": {"key": "/books/OL1M", "works": [{"key": "/works/OL1W"}]}}
    processor.datas = {"olid:OL1M": {"key": "/books/OL1M", "url": ""}}
    processor.detailss = {}
    processor.iaid_to_ed = {f"ia{i}": {"key": f"/books/OL{i}M", "publish_date": date} for i, date in enumerate(publish_dates, start=2)}
    processor.iaid_to_meta = {iaid: {"collection": [collection]} for iaid in processor.iaid_to_ed}
    processor.wkey_to_iaids = {"/works/OL1W": list(processor.iaid_to_ed)}
    return processor.make_record(["olid:OL1M"])["items"]


@pytest.mark.parametrize(
    ("publish_date", "expected"),
    [
        ("2005", "2005"),
        ("May 2005", "2005"),
        ("c2005", "2005"),
        ("Jan 01, 2005", "2005"),
        ("January 1, 2005", "2005"),
        ("20050101", "2005"),
        ("n.d.", ""),
        ("", ""),
    ],
)
def test_item_publish_date_is_the_year(publish_date, expected, mock_site):
    assert [item["publishDate"] for item in _get_items("inlibrary", [publish_date])] == [expected]


@pytest.mark.parametrize(
    ("collection", "expected"),
    [
        ("inlibrary", ["2010", "1990", ""]),  # lendable: newest first
        ("some other collection", ["1990", "2010", ""]),  # full access: oldest first
    ],
)
def test_undated_items_sort_last(collection, expected, mock_site):
    assert [item["publishDate"] for item in _get_items(collection, ["", "1990", "2010"])] == expected


@pytest.mark.asyncio
async def test_readlinks_forwards_base_url(monkeypatch, mock_site):
    captured = {}

    class FakeReadProcessor:
        def __init__(self, options, base_url=None):
            captured["base_url"] = base_url

        async def process(self, req):
            return {}

    monkeypatch.setattr(readlinks, "ReadProcessor", FakeReadProcessor)

    result = await readlinks.readlinks("isbn:1234567890", {}, base_url="http://example.com")

    assert captured["base_url"] == "http://example.com"
    assert result == {}


@pytest.mark.asyncio
async def test_process_maps_each_iaid_to_its_metadata(monkeypatch, mock_site):
    async def get_metadata_async(iaid):
        return {"identifier": iaid, "collection": ["inlibrary"]}

    async def no_docs(bib_keys):
        return {}

    async def same_docs(docs):
        return docs

    async def nothing_checked_out(ocaids):
        return set()

    async def get_solr_fields_for_works(field, wkeys, clip_limit=None):
        return {"/works/OL1W": ["ia1", "ia2"]}

    async def no_editions(ocaids):
        return []

    monkeypatch.setattr(readlinks, "find_editions_by_ocaid", no_editions)
    monkeypatch.setattr(readlinks.dynlinks, "query_docs", no_docs)
    monkeypatch.setattr(readlinks.dynlinks, "add_availability", same_docs)
    monkeypatch.setattr(readlinks.lending, "get_checked_out_async", nothing_checked_out)
    monkeypatch.setattr(readlinks, "get_solr_fields_for_works", get_solr_fields_for_works)
    monkeypatch.setattr(readlinks.ia, "get_metadata_async", get_metadata_async)

    processor = readlinks.ReadProcessor({})
    await processor.process("olid:OL1M")

    assert processor.iaid_to_meta == {
        "ia1": {"identifier": "ia1", "collection": ["inlibrary"]},
        "ia2": {"identifier": "ia2", "collection": ["inlibrary"]},
    }


@pytest.mark.asyncio
async def test_get_ia_metadata_concurrently_overlaps_calls_up_to_the_cap(monkeypatch):
    in_flight = 0
    peak = 0
    calls = []
    # Only three calls can get past this together, so fetching one at a time times out here.
    first_three = asyncio.Barrier(3)

    async def get_metadata_async(iaid):
        nonlocal in_flight, peak
        calls.append(iaid)
        in_flight += 1
        peak = max(peak, in_flight)
        try:
            if iaid in {"ia0", "ia1", "ia2"}:
                await asyncio.wait_for(first_three.wait(), timeout=5)
            await asyncio.sleep(0)
            return {"identifier": iaid}
        finally:
            in_flight -= 1

    monkeypatch.setattr(readlinks.ia, "get_metadata_async", get_metadata_async)

    iaids = [f"ia{i}" for i in range(10)]
    result = await readlinks.get_ia_metadata_concurrently([*iaids, "ia0"], max_in_flight=3)

    assert result == {iaid: {"identifier": iaid} for iaid in iaids}
    assert peak == 3
    assert sorted(calls) == sorted(iaids)


@pytest.mark.asyncio
async def test_process_never_reads_the_sync_site(monkeypatch, mock_site):
    mock_site.quicksave("/authors/OL1A", "/type/author", name="Mark Twain")
    mock_site.quicksave("/works/OL1W", "/type/work", title="Tom Sawyer", authors=[{"author": {"key": "/authors/OL1A"}}])
    mock_site.quicksave(
        "/books/OL1M",
        "/type/edition",
        title="Tom Sawyer",
        ocaid="ia1",
        works=[{"key": "/works/OL1W"}],
        authors=[{"key": "/authors/OL1A"}],
    )

    def sync_read(*args, **kwargs):
        pytest.fail("read the sync site, which blocks the event loop")

    async def things(query):
        assert query == {"type": "/type/edition", "ocaid": ["ia1"], "limit": 1000}
        return ["/books/OL1M"]

    async def get_many(keys):
        return {key: copy.deepcopy(mock_site.docs[key]) for key in keys}

    monkeypatch.setattr(readlinks.infobase_async, "things", things)
    monkeypatch.setattr(readlinks.infobase_async, "get_many", get_many)
    for name in ("get", "get_many", "things"):
        monkeypatch.setattr(mock_site, name, sync_read)

    async def same_docs(docs):
        return docs

    async def nothing_checked_out(ocaids):
        return set()

    async def get_solr_fields_for_works(field, wkeys, clip_limit=None):
        return {"/works/OL1W": ["ia1"]}

    async def get_metadata_async(iaid):
        return {"identifier": iaid, "collection": ["inlibrary"]}

    monkeypatch.setattr(readlinks.dynlinks, "add_availability", same_docs)
    monkeypatch.setattr(readlinks.lending, "get_checked_out_async", nothing_checked_out)
    monkeypatch.setattr(readlinks, "get_solr_fields_for_works", get_solr_fields_for_works)
    monkeypatch.setattr(readlinks.ia, "get_metadata_async", get_metadata_async)

    result = await readlinks.ReadProcessor({}, "http://example.com").process("olid:OL1M")

    record = result["olid:OL1M"]
    assert record["records"]["/books/OL1M"]["data"]["authors"] == [{"url": "http://example.com/authors/OL1A/Mark_Twain", "name": "Mark Twain"}]
    assert record["records"]["/books/OL1M"]["details"]["details"]["authors"] == [{"key": "/authors/OL1A", "name": "Mark Twain"}]
    assert [item["itemURL"] for item in record["items"]] == ["http://openlibrary.org/books/OL1M/Tom_Sawyer/borrow"]


@pytest.mark.asyncio
async def test_find_editions_by_ocaid_batches_and_sorts(monkeypatch):
    queries = []

    async def things(query):
        queries.append(query)
        return ["/books/OL10M", "/books/OL9M"] if "ia0" in query["ocaid"] else ["/books/OL2M"]

    monkeypatch.setattr(readlinks.infobase_async, "things", things)

    # "ia0" is on two of the works, and two editions share it.
    keys = await readlinks.find_editions_by_ocaid([*(f"ia{i}" for i in range(501)), "ia0"])

    assert keys == ["/books/OL2M", "/books/OL9M", "/books/OL10M"]
    assert [len(q["ocaid"]) for q in queries] == [500, 1]
