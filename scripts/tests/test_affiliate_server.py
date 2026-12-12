"""
# docker compose run --rm home pytest scripts/tests/test_affiliate_server.py
"""

import json
import sys
from datetime import datetime
from typing import Any, ClassVar
from unittest.mock import MagicMock, patch

import pytest
import web

# TODO: Can we remove _init_path someday :(
sys.modules["_init_path"] = MagicMock()
from scripts import affiliate_server
from scripts.affiliate_server import (
    PrioritizedIdentifier,
    Priority,
    amazon_batch_name,
    load_config,
    make_cache_key,
    process_google_book,
)


def test_prioritized_identifier_equality_set_uniqueness() -> None:
    """
    `PrioritizedIdentifier` is unique in a set when no other class instance
    in the set has the same identifier.
    """
    identifier_1 = PrioritizedIdentifier(identifier="1111111111")
    identifier_2 = PrioritizedIdentifier(identifier="2222222222")

    set_one = set()
    set_one.update([identifier_1, identifier_1])
    assert len(set_one) == 1

    set_two = set()
    set_two.update([identifier_1, identifier_2])
    assert len(set_two) == 2


def test_prioritized_identifier_serialize_to_json() -> None:
    """
    `PrioritizedIdentifier` needs to be be serializable to JSON because it is sometimes
    called in, e.g. `json.dumps()`.
    """
    p_identifier = PrioritizedIdentifier(identifier="1111111111", priority=Priority.HIGH)
    dumped_identifier = json.dumps(p_identifier.to_dict())
    dict_identifier = json.loads(dumped_identifier)

    assert dict_identifier["priority"] == "HIGH"
    assert isinstance(dict_identifier["timestamp"], str)


@pytest.mark.parametrize(
    ("isbn_or_asin", "expected_key"),
    [
        ({"isbn_10": [], "isbn_13": ["9780747532699"]}, "9780747532699"),  # Use 13.
        (
            {"isbn_10": ["0747532699"], "source_records": ["amazon:B06XYHVXVJ"]},
            "9780747532699",
        ),  # 10 -> 13.
        (
            {"isbn_10": [], "isbn_13": [], "source_records": ["amazon:B06XYHVXVJ"]},
            "B06XYHVXVJ",
        ),  # Get non-ISBN 10 ASIN from `source_records` if necessary.
        ({"isbn_10": [], "isbn_13": [], "source_records": []}, ""),  # Nothing to use.
        ({}, ""),  # Nothing to use.
    ],
)
def test_make_cache_key(isbn_or_asin: dict[str, Any], expected_key: str) -> None:
    got = make_cache_key(isbn_or_asin)
    assert got == expected_key


# Sample Google Book data with all fields present
complete_book_data = {
    "kind": "books#volumes",
    "totalItems": 1,
    "items": [
        {
            "kind": "books#volume",
            "id": "YJ1uQwAACAAJ",
            "etag": "a6JFgm2Cyu0",
            "selfLink": "https://www.googleapis.com/books/v1/volumes/YJ1uQwAACAAJ",
            "volumeInfo": {
                "title": "Бал моей мечты",
                "subtitle": "[для сред. шк. возраста]",
                "authors": ["Светлана Лубенец"],
                "publishedDate": "2009",
                "industryIdentifiers": [
                    {"type": "ISBN_10", "identifier": "5699350136"},
                    {"type": "ISBN_13", "identifier": "9785699350131"},
                ],
                "pageCount": 153,
                "publisher": "Some Publisher",
                "description": "A cool book",
            },
            "saleInfo": {
                "country": "US",
                "saleability": "NOT_FOR_SALE",
                "isEbook": False,
            },
            "accessInfo": {
                "country": "US",
                "viewability": "NO_PAGES",
            },
        }
    ],
}

# Expected output for the complete book data
expected_output_complete = {
    "isbn_10": ["5699350136"],
    "isbn_13": ["9785699350131"],
    "title": "Бал моей мечты",
    "subtitle": "[для сред. шк. возраста]",
    "authors": [{"name": "Светлана Лубенец"}],
    "source_records": ["google_books:9785699350131"],
    "publishers": ["Some Publisher"],
    "publish_date": "2009",
    "number_of_pages": 153,
    "description": "A cool book",
}


# Parametrized tests for different missing fields
@pytest.mark.parametrize(
    ("input_data", "expected_output"),
    [
        (complete_book_data, expected_output_complete),
        # Missing ISBN_13
        (
            {
                "kind": "books#volumes",
                "totalItems": 1,
                "items": [
                    {
                        "volumeInfo": {
                            "title": "Бал моей мечты",
                            "authors": ["Светлана Лубенец"],
                            "publishedDate": "2009",
                            "industryIdentifiers": [{"type": "ISBN_10", "identifier": "5699350136"}],
                            "pageCount": 153,
                            "publisher": "Some Publisher",
                        }
                    }
                ],
            },
            {
                "isbn_10": ["5699350136"],
                "isbn_13": [],
                "title": "Бал моей мечты",
                "subtitle": None,
                "authors": [{"name": "Светлана Лубенец"}],
                "source_records": ["google_books:5699350136"],
                "publishers": ["Some Publisher"],
                "publish_date": "2009",
                "number_of_pages": 153,
                "description": None,
            },
        ),
        # Missing authors
        (
            {
                "kind": "books#volumes",
                "totalItems": 1,
                "items": [
                    {
                        "volumeInfo": {
                            "title": "Бал моей мечты",
                            "publishedDate": "2009",
                            "industryIdentifiers": [
                                {"type": "ISBN_10", "identifier": "5699350136"},
                                {"type": "ISBN_13", "identifier": "9785699350131"},
                            ],
                            "pageCount": 153,
                            "publisher": "Some Publisher",
                        }
                    }
                ],
            },
            {
                "isbn_10": ["5699350136"],
                "isbn_13": ["9785699350131"],
                "title": "Бал моей мечты",
                "subtitle": None,
                "authors": [],
                "source_records": ["google_books:9785699350131"],
                "publishers": ["Some Publisher"],
                "publish_date": "2009",
                "number_of_pages": 153,
                "description": None,
            },
        ),
        # Missing everything but the title and ISBN 13.
        (
            {
                "kind": "books#volumes",
                "totalItems": 1,
                "items": [
                    {
                        "volumeInfo": {
                            "title": "Бал моей мечты",
                            "industryIdentifiers": [{"type": "ISBN_13", "identifier": "9785699350131"}],
                        }
                    }
                ],
            },
            {
                "isbn_10": [],
                "isbn_13": ["9785699350131"],
                "title": "Бал моей мечты",
                "subtitle": None,
                "authors": [],
                "source_records": ["google_books:9785699350131"],
                "publishers": [],
                "publish_date": "",
                "number_of_pages": None,
                "description": None,
            },
        ),
    ],
)
def test_process_google_book(input_data, expected_output):
    """
    Test a few permutations to make sure the function can handle missing fields.

    It is assumed there will always be an ISBN 10 or 13 as that is what this queries
    by. If both are absent this will crash.
    """
    assert process_google_book(input_data) == expected_output


def test_process_google_book_no_items():
    """Sometimes there will be no results from Google Books."""
    input_data = {"kind": "books#volumes", "totalItems": 0, "items": []}
    assert process_google_book(input_data) is None


def test_process_google_book_multiple_items():
    """We should only get one result per ISBN."""
    input_data = {
        "kind": "books#volumes",
        "totalItems": 2,
        "items": [
            {"volumeInfo": {"title": "Book One"}},
            {"volumeInfo": {"title": "Book Two"}},
        ],
    }
    assert process_google_book(input_data) is None


class TestLoadConfigRequiresCreatorsAPI:
    """
    The Creators API is the only supported Amazon client as of #13277; the legacy
    PA-API fallback was removed once Creators was confirmed live in production.

    Before that, `load_config` silently downgraded to legacy whenever Creators
    credentials were incomplete -- which is why the outage post-mortem could not tell
    from the code which client was serving traffic. These pin that a downgrade can no
    longer happen quietly.
    """

    CREATORS: ClassVar[dict[str, str]] = {"key": "ck", "secret": "cs", "id": "ci", "version": "3.1"}
    LEGACY: ClassVar[dict[str, str]] = {"key": "lk", "secret": "ls", "id": "li"}

    def _load(self, creators: dict | None, legacy: dict | None):
        """Run load_config against a synthetic config; return the patched Creators class."""
        cfg: dict[str, Any] = {"http_proxy": "http://user:pass@squid:3128"}
        if creators is not None:
            cfg["amazon_creators_api"] = creators
        if legacy is not None:
            cfg["amazon_api"] = legacy

        with (
            patch("scripts.affiliate_server.setup_for_script"),
            patch("scripts.affiliate_server.stats"),
            patch("scripts.affiliate_server.config", new=cfg),
            patch("scripts.affiliate_server.AmazonCreatorsAPI") as creators_cls,
            patch.object(web, "amazon_api", None, create=True),  # load_config() sets it
        ):
            load_config("openlibrary.yml")
            return creators_cls

    def test_creators_credentials_build_the_client(self):
        assert self._load(self.CREATORS, None).called

    def test_only_legacy_credentials_raises(self):
        """Legacy creds no longer buy a working affiliate server -- fail, don't downgrade."""
        with pytest.raises(RuntimeError, match="missing required amazon_creators_api"):
            self._load(None, self.LEGACY)

    def test_partial_creators_credentials_raises(self):
        """One missing key must fail loudly, not half-configure or revert to legacy."""
        with pytest.raises(RuntimeError, match="missing required amazon_creators_api"):
            self._load({"key": "ck", "secret": None, "id": "ci"}, self.LEGACY)


def test_amazon_batch_name_is_monthly():
    assert amazon_batch_name(datetime(2026, 12, 1)) == "amazon-2026-12"
    assert amazon_batch_name(datetime(2027, 1, 31)) == "amazon-2027-01"


AMAZON_PRODUCT = {
    "title": "Boundless",
    "source_records": ["amazon:1628603976"],
    "isbn_10": ["1628603976"],
    "isbn_13": ["9781628603972"],
    "price": "$54.06",
    "price_amt": 5406,
    "url": "https://www.amazon.com/dp/1628603976/?tag=internetarchi-20",
    "product_group": "Book",
}


def test_process_amazon_batch_stages_acquisitions_with_content_addressed_ia_id():
    """The staged record carries the price as an acquisition and a content-addressed ia_id."""
    amazon_api = MagicMock()
    amazon_api.get_products.return_value = [dict(AMAZON_PRODUCT)]
    batch = MagicMock()
    with (
        patch.object(web, "amazon_api", amazon_api, create=True),
        patch.object(affiliate_server, "config", MagicMock()),
        patch.object(affiliate_server, "stats"),
        patch.object(affiliate_server, "cache"),
        patch.object(affiliate_server, "get_current_batch", return_value=batch),
    ):
        affiliate_server.process_amazon_batch({PrioritizedIdentifier(identifier="1628603976")})

    batch.add_items.assert_called_once()
    items = batch.add_items.call_args[0][0]
    assert len(items) == 1
    item = items[0]
    assert item["status"] == "staged"
    # content-addressed: amazon:ASIN:sha -> two colons.
    assert item["ia_id"].startswith("amazon:1628603976:")
    assert item["ia_id"].count(":") == 2
    acquisition = item["data"]["acquisitions"][0]
    assert acquisition["provider_name"] == "amazon"
    assert acquisition["local_id"] == "9781628603972"  # ISBN-13 preferred over ASIN
    assert acquisition["data"]["price"] == {"currency": "USD", "value": 54.06}
    assert acquisition["data"]["link"]["href"] == AMAZON_PRODUCT["url"]
