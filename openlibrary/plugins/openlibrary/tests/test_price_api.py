import asyncio
import threading

import pytest

from openlibrary.plugins.openlibrary import api

ISBN = "9780140328721"
AMAZON_BOOK = {"product_group": "Book", "title": "Fantastic Mr. Fox"}


class FakeInfobase:
    def __init__(self):
        self.editions: dict[str, dict] = {}

    async def things(self, query):
        field = next(k for k in query if k != "type")
        return [key for key, ed in self.editions.items() if query[field] in ed.get(field, [])]

    async def get(self, key):
        return self.editions.get(key)


@pytest.fixture
def price_api(monkeypatch):
    """Patch the vendors and Infobase; returns (infobase, imports, amazon) to arrange and inspect a call."""
    infobase = FakeInfobase()
    imports: list[dict] = []
    amazon: dict = {"value": AMAZON_BOOK}

    async def get_amazon(*args, **kwargs):
        return amazon["value"]

    async def no_bwb(*args, **kwargs):
        return {}

    def import_edition(metadata):
        imports.append(metadata)
        infobase.editions["/books/OL1M"] = {"key": "/books/OL1M", "isbn_13": [ISBN]}
        return "/books/OL1M"

    monkeypatch.setattr(api, "get_amazon_metadata_async", get_amazon)
    monkeypatch.setattr(api, "get_betterworldbooks_metadata", no_bwb)
    monkeypatch.setattr(api, "infobase_async", infobase)
    monkeypatch.setattr(api, "import_edition_from_amazon_metadata", import_edition)
    return infobase, imports, amazon


def test_existing_edition_returns_key_and_ocaid(price_api):
    infobase, imports, _ = price_api
    infobase.editions["/books/OL1M"] = {"key": "/books/OL1M", "isbn_13": [ISBN], "ocaid": "fantasticmrfox"}

    result = asyncio.run(api.get_price_data_async(ISBN, ""))

    assert result == {"amazon": AMAZON_BOOK, "betterworldbooks": {}, "key": "/books/OL1M", "ocaid": "fantasticmrfox"}
    assert imports == []


@pytest.mark.parametrize("amazon_value", [None, {"product_group": "DVD"}])
def test_missing_edition_is_not_imported_without_amazon_book(price_api, amazon_value):
    _, imports, amazon = price_api
    amazon["value"] = amazon_value

    result = asyncio.run(api.get_price_data_async(ISBN, ""))

    assert "key" not in result
    assert imports == []


def test_concurrent_misses_import_the_edition_once(price_api):
    _, imports, _ = price_api

    async def two_requests():
        return await asyncio.gather(api.get_price_data_async(ISBN, ""), api.get_price_data_async(ISBN, ""))

    results = asyncio.run(two_requests())

    assert len(imports) == 1
    assert [r.get("key") for r in results] == ["/books/OL1M", "/books/OL1M"]


def test_import_runs_off_the_event_loop_thread(price_api, monkeypatch):
    threads = []

    def import_edition(metadata):
        threads.append(threading.current_thread())

    monkeypatch.setattr(api, "import_edition_from_amazon_metadata", import_edition)

    async def call():
        await api.get_price_data_async(ISBN, "")
        return threading.current_thread()

    loop_thread = asyncio.run(call())

    assert threads
    assert loop_thread not in threads
