import asyncio
import threading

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
async def test_process_reads_the_site_off_the_event_loop(monkeypatch, mock_site):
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

    loop_thread = threading.get_ident()
    reads = []

    def record_thread(name):
        read = getattr(mock_site, name)

        def recorded(*args, **kwargs):
            reads.append((name, threading.get_ident()))
            return read(*args, **kwargs)

        monkeypatch.setattr(mock_site, name, recorded)

    for name in ("get", "get_many", "things"):
        record_thread(name)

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
    assert {name for name, _ in reads} >= {"get_many", "things"}
    assert [name for name, thread in reads if thread == loop_thread] == []
