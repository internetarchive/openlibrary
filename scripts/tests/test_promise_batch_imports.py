import asyncio
import gzip
import json
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import httpx2
import pytest

# promise_batch_imports imports _init_path (for its side effect), which only works from the scripts directory.
sys.modules["_init_path"] = MagicMock()

from .. import promise_batch_imports
from ..promise_batch_imports import (
    MAX_CONCURRENT_LOOKUPS,
    MAX_CONSECUTIVE_LOOKUP_ERRORS,
    PALLET_COUNTERS,
    batch_import,
    find_promise_ids,
    format_date,
    main,
    map_book_to_olbook,
    stage_incomplete_records_for_import,
    write_pallet_dates,
)

TEST_BOOK_NO_ASIN = {
    "BookBarcode": "S0-FPI-987",
    "PackedLocation": "Mishawaka",
    "Sort": "Never Seen",
    "BookSKUB": "S0-FPI-987",
    "ISBN": "9780990697091",
    "ProductJSON": {
        "ISBN": "9780990697091",
        "Title": "Yely's Holiday Traditions",
        "MasterProductId": "62590913",
        "BookId": "0",
        "Author": "Maria Isabel Medina-Berrios",
        "Publisher": "The Kemper Foundation",
        "PublicationDate": "20151215",
        "BisacCategory": "Juvenile Fiction",
    },
}


@pytest.mark.parametrize(
    ("date", "only_year", "expected"),
    [
        ("20001020", False, "2000-10-20"),
        ("20000101", True, "2000"),
        ("20000000", True, "2000"),
    ],
)
def test_format_date(date, only_year, expected) -> None:
    assert format_date(date=date, only_year=only_year) == expected


def test_map_book_to_olbook():
    expected = {
        "local_id": ["urn:bwbsku:S0-FPI-987"],
        "isbn_13": ["9780990697091"],
        "title": "Yely's Holiday Traditions",
        "authors": [{"name": "Maria Isabel Medina-Berrios"}],
        "publishers": ["The Kemper Foundation"],
        "source_records": ["promise:bwb_daily_pallets_2026-01-09:S0-FPI-987"],
        "publish_date": "2015-12-15",
    }
    assert map_book_to_olbook(TEST_BOOK_NO_ASIN, promise_id="bwb_daily_pallets_2026-01-09") == expected


def incomplete_books(n: int) -> list[dict]:
    return [{"isbn_13": [f"97800000000{i:02d}"], "title": "T"} for i in range(n)]


@pytest.fixture
def lookup():
    # One lookup at a time keeps the lookups, and so their results, in order.
    with (
        patch("scripts.promise_batch_imports.stage_bookworm_metadata_async", new_callable=AsyncMock) as stage,
        patch("scripts.promise_batch_imports.MAX_CONCURRENT_LOOKUPS", 1),
    ):
        yield stage


def test_stage_incomplete_records_counts_hits_misses_and_errors(lookup):
    lookup.side_effect = [{"title": "T"}, None, httpx2.ConnectError("down"), {"title": "T"}]
    metrics = MagicMock()
    stage_incomplete_records_for_import(incomplete_books(4), metrics)
    assert [c.kwargs["result"] for c in metrics.inc.call_args_list if c.args[0] == "lookups"] == ["hit", "miss", "error", "hit"]
    assert lookup.call_args.kwargs["raise_on_error"] is True


def test_stage_incomplete_records_reports_progress_for_every_record(lookup):
    lookup.return_value = None
    complete = {"title": "T", "authors": [{"name": "A"}], "publish_date": "2020"}
    metrics = MagicMock()
    stage_incomplete_records_for_import([complete, *incomplete_books(2)], metrics)
    assert [c.args for c in metrics.progress.call_args_list] == [(1, 3), (2, 3), (3, 3)]


def test_stage_incomplete_records_looks_up_concurrently():
    running = 0
    all_running = asyncio.Event()

    async def wait_for_the_other_lookups(*args, **kwargs):
        nonlocal running
        running += 1
        if running == MAX_CONCURRENT_LOOKUPS:
            all_running.set()
        await asyncio.wait_for(all_running.wait(), timeout=5)

    with (
        patch("scripts.promise_batch_imports.stage_bookworm_metadata_async", side_effect=wait_for_the_other_lookups) as lookup,
    ):
        stage_incomplete_records_for_import(incomplete_books(MAX_CONCURRENT_LOOKUPS), MagicMock())
    assert lookup.call_count == MAX_CONCURRENT_LOOKUPS


def test_stage_incomplete_records_gives_up_when_the_server_is_down(lookup):
    lookup.side_effect = httpx2.ConnectError("down")
    with pytest.raises(RuntimeError, match="in a row failed"):
        stage_incomplete_records_for_import(incomplete_books(MAX_CONSECUTIVE_LOOKUP_ERRORS + 5), MagicMock())
    assert lookup.call_count == MAX_CONSECUTIVE_LOOKUP_ERRORS


def test_stage_incomplete_records_keeps_going_when_errors_are_scattered(lookup):
    lookup.side_effect = ([httpx2.ReadTimeout("slow")] * (MAX_CONSECUTIVE_LOOKUP_ERRORS - 1) + [None]) * 2
    stage_incomplete_records_for_import(incomplete_books(MAX_CONSECUTIVE_LOOKUP_ERRORS * 2), MagicMock())


class _Chunks(httpx2.SyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks

    def __iter__(self):
        return iter(self.chunks)


def _install_transport(monkeypatch, handler):
    seen: list[httpx2.Request] = []
    responses: list[httpx2.Response] = []

    def wrapped(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        response = handler(request)
        responses.append(response)
        return response

    real_client = promise_batch_imports.httpx2.Client
    monkeypatch.setattr(promise_batch_imports.httpx2, "Client", lambda **kwargs: real_client(transport=httpx2.MockTransport(wrapped), **kwargs))
    return seen, responses


def test_batch_import_counts_added_and_already_present(monkeypatch):
    pallet = json.dumps([{"BookSKUB": f"S{i}", "ISBN": "9780990697091"} for i in range(3)]).encode()
    seen, responses = _install_transport(monkeypatch, lambda request: httpx2.Response(200, stream=_Chunks([pallet[:20], pallet[20:]])))
    batch = MagicMock()
    batch.dedupe_items.side_effect = lambda items: items[:1]
    batch.add_items.return_value = 1
    metrics = MagicMock()
    with (
        patch("scripts.promise_batch_imports.stage_incomplete_records_for_import") as stage,
        patch("scripts.promise_batch_imports.Batch") as Batch,
    ):
        Batch.find.return_value = batch
        assert batch_import("bwb_daily_pallets_2026-12-17", metrics) == 3
    assert len(seen) == 1
    assert str(seen[0].url).endswith("/bwb_daily_pallets_2026-12-17/DailyPallets__2026-12-17.json")
    assert seen[0].extensions["timeout"] == {"connect": 10, "read": 60, "write": None, "pool": None}
    assert responses[0].is_closed
    assert [c.args for c in metrics.inc.call_args_list] == [("added", 1), ("already_present", 2)]
    assert [book["local_id"] for book in stage.call_args.args[0]] == [["urn:bwbsku:S0"]]


def test_find_promise_ids_defaults_to_the_past_week(monkeypatch):
    seen, responses = _install_transport(
        monkeypatch,
        lambda request: httpx2.Response(200, json={"response": {"docs": [{"identifier": "bwb_daily_pallets_2026-12-17"}]}}),
    )
    assert find_promise_ids("") == ["bwb_daily_pallets_2026-12-17"]
    assert "publicdate" in str(seen[0].url)
    assert seen[0].extensions["timeout"] == {"connect": 10, "read": 60, "write": None, "pool": None}
    assert responses[0].is_closed


def test_batch_import_streams_compressed_large_pallet(monkeypatch):
    pallet = json.dumps([{"BookSKUB": f"S{i}", "ISBN": "9780990697091"} for i in range(250)]).encode()
    compressed = gzip.compress(pallet)
    chunks = [compressed[i : i + 512] for i in range(0, len(compressed), 512)]
    seen, responses = _install_transport(
        monkeypatch,
        lambda request: httpx2.Response(200, stream=_Chunks(chunks), headers={"Content-Encoding": "gzip"}),
    )
    with (
        patch("scripts.promise_batch_imports.stage_incomplete_records_for_import"),
        patch("scripts.promise_batch_imports.Batch") as Batch,
    ):
        Batch.find.return_value = MagicMock(dedupe_items=lambda items: items, add_items=len)
        assert batch_import("bwb_daily_pallets_2026-12-17", MagicMock()) == 250
    assert len(seen) == 1
    assert responses[0].is_closed


def test_batch_import_http_error_closes_response(monkeypatch):
    _, responses = _install_transport(monkeypatch, lambda request: httpx2.Response(503, stream=_Chunks([b"unavailable"])))
    with pytest.raises(httpx2.HTTPStatusError):
        batch_import("bwb_daily_pallets_2026-12-17", MagicMock())
    assert responses[0].is_closed


def test_batch_import_timeout_propagates(monkeypatch):
    def handler(request):
        raise httpx2.ReadTimeout("slow")

    _install_transport(monkeypatch, handler)
    with pytest.raises(httpx2.ReadTimeout):
        batch_import("bwb_daily_pallets_2026-12-17", MagicMock())


def test_write_pallet_dates(tmp_path):
    ids = ["bwb_daily_pallets_2026-12-17", "bwb_daily_pallets_2026-12-16"]
    out = tmp_path / "not-yet-created" / "pallets"
    with patch("scripts.promise_batch_imports.find_promise_ids", return_value=ids):
        write_pallet_dates(None, str(out))
    assert json.loads(out.read_text()) == ["2026-12-17", "2026-12-16"]


def test_main_starts_the_pallet_counters_at_zero_before_any_work():
    calls = []
    with (
        patch("scripts.promise_batch_imports.JobMetrics") as JobMetrics,
        patch("scripts.promise_batch_imports.find_promise_ids", side_effect=lambda dates: calls.append("find") or []),
        patch("scripts.promise_batch_imports.load_config"),
    ):
        metrics = JobMetrics.return_value.__enter__.return_value
        metrics.inc.side_effect = lambda name, n: calls.append((name, n))
        main(dates="2026-12-17")
    assert calls == [*((name, 0) for name in PALLET_COUNTERS), "find"]
