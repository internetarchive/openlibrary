"""
# docker compose run --rm home pytest scripts/tests/test_affiliate_server.py
"""

import json
import sys
import time
from typing import Any, ClassVar
from unittest.mock import MagicMock, patch

import pytest
import web
from cashews import Cache

# TODO: Can we remove _init_path someday :(
sys.modules["_init_path"] = MagicMock()
from openlibrary.mocks.mock_infobase import mock_site  # noqa: F401
from openlibrary.utils.async_utils import async_bridge
from scripts.affiliate_server import (
    PrioritizedIdentifier,
    Priority,
    fetch_google_book,
    get_editions_for_books,
    get_isbns_from_book,
    get_isbns_from_books,
    get_pending_books,
    load_config,
    make_cache_key,
    process_google_book,
    stage_from_google_books,
)

ol_editions = {
    f"123456789{i}": {
        "type": "/type/edition",
        "key": f"/books/OL{i}M",
        "isbn_10": [f"123456789{i}"],
        "isbn_13": [f"123456789012{i}"],
        "covers": [int(f"1234567{i}")],
        "title": f"Book {i}",
        "authors": [{"key": f"/authors/OL{i}A"}],
        "publishers": [f"Publisher {i}"],
        "publish_date": f"Aug 0{i}, 2023",
        "number_of_pages": int(f"{i}00"),
    }
    for i in range(8)
}
ol_editions["1234567891"].pop("covers")
ol_editions["1234567892"].pop("title")
ol_editions["1234567893"].pop("authors")
ol_editions["1234567894"].pop("publishers")
ol_editions["1234567895"].pop("publish_date")
ol_editions["1234567896"].pop("number_of_pages")

amz_books = {
    f"123456789{i}": {
        "isbn_10": [f"123456789{i}"],
        "isbn_13": [f"12345678901{i}"],
        "cover": [int(f"1234567{i}")],
        "title": f"Book {i}",
        "authors": [{"name": f"Last_{i}a, First"}, {"name": f"Last_{i}b, First"}],
        "publishers": [f"Publisher {i}"],
        "publish_date": f"Aug 0{i}, 2023",
        "number_of_pages": int(f"{i}00"),
    }
    for i in range(8)
}


def test_ol_editions_and_amz_books():
    assert len(ol_editions) == len(amz_books) == 8


def test_get_editions_for_books(mock_site):  # noqa: F811
    """
    Attempting to save many ol editions and then get them back...
    """
    start = len(mock_site.docs)
    mock_site.save_many(list(ol_editions.values()))
    assert len(mock_site.docs) - start == len(ol_editions)
    editions = get_editions_for_books(amz_books.values())
    assert len(editions) == len(ol_editions)
    assert sorted(edition.key for edition in editions) == [f"/books/OL{i}M" for i in range(8)]


def test_get_pending_books(mock_site):  # noqa: F811
    """
    Testing get_pending_books() with no ol editions saved and then with ol editions.
    """
    # All books will be pending if they have no corresponding ol editions
    assert len(get_pending_books(amz_books.values())) == len(amz_books)
    # Save corresponding ol editions into the mock site
    start = len(mock_site.docs)
    mock_site.save_many(list(ol_editions.values()))  # Save the ol editions
    assert len(mock_site.docs) - start == len(ol_editions)
    books = get_pending_books(amz_books.values())
    assert len(books) == 6  # Only 6 books are missing covers, titles, authors, etc.


def test_get_isbns_from_book():
    """
    Testing get_isbns_from_book() with a book that has both isbn_10 and isbn_13.
    """
    book = {
        "isbn_10": ["1234567890"],
        "isbn_13": ["1234567890123"],
    }
    assert get_isbns_from_book(book) == ["1234567890", "1234567890123"]


def test_get_isbns_from_books():
    """
    Testing get_isbns_from_books() with a list of books that have both isbn_10 and isbn_13.
    """
    books = [
        {
            "isbn_10": ["1234567890"],
            "isbn_13": ["1234567890123"],
        },
        {
            "isbn_10": ["1234567891"],
            "isbn_13": ["1234567890124"],
        },
    ]
    assert get_isbns_from_books(books) == [
        "1234567890",
        "1234567890123",
        "1234567890124",
        "1234567891",
    ]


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


class TestFetchGoogleBook:
    ISBN: ClassVar[str] = "9780140328721"
    API_KEY: ClassVar[str] = "test-google-books-api-key"

    def test_200_returns_json_and_sends_api_key_in_header(self):
        response = MagicMock(status_code=200)
        response.json.return_value = {"kind": "books#volumes", "totalItems": 1}

        with (
            patch("scripts.affiliate_server.requests.get", return_value=response) as mock_get,
            patch("scripts.affiliate_server.stats.increment") as mock_increment,
            patch(
                "scripts.affiliate_server.config",
                new={"google_books_api": {"key": self.API_KEY}},
            ),
        ):
            result = fetch_google_book(self.ISBN)

        assert result == response.json.return_value
        mock_increment.assert_not_called()
        assert mock_get.call_args.kwargs["headers"] == {
            "User-Agent": "Open Library BookWorm/1.0",
            "X-Goog-Api-Key": self.API_KEY,
        }
        assert self.API_KEY not in mock_get.call_args.args[0]

    @pytest.mark.parametrize("status_code", [400, 403, 429, 500])
    def test_non_200_is_logged_and_counted(self, status_code, caplog):
        response = MagicMock(status_code=status_code)

        with (
            caplog.at_level("WARNING", logger="affiliate-server"),
            patch("scripts.affiliate_server.requests.get", return_value=response) as mock_get,
            patch("scripts.affiliate_server.stats.increment") as mock_increment,
            patch(
                "scripts.affiliate_server.config",
                new={"google_books_api": {"key": self.API_KEY}},
            ),
        ):
            result = fetch_google_book(self.ISBN)

        assert result is None
        mock_increment.assert_any_call("ol.affiliate.google.total_fetch_errors")
        mock_increment.assert_any_call(f"ol.affiliate.google.fetch_errors.{status_code}")
        assert mock_increment.call_count == 2
        assert f"HTTP {status_code} for ISBN {self.ISBN}" in caplog.text
        assert self.API_KEY not in caplog.text
        assert self.API_KEY not in mock_get.call_args.args[0]

    def test_no_api_key_is_sent_when_not_configured(self):
        response = MagicMock(status_code=200)
        response.json.return_value = {"items": []}

        with (
            patch("scripts.affiliate_server.requests.get", return_value=response) as mock_get,
            patch("scripts.affiliate_server.config", new={}),
        ):
            fetch_google_book(self.ISBN)

        assert mock_get.call_args.kwargs["headers"] == {
            "User-Agent": "Open Library BookWorm/1.0",
        }

    def test_request_exception_is_logged_and_counted_separately(self, caplog):
        with (
            caplog.at_level("ERROR", logger="affiliate-server"),
            patch(
                "scripts.affiliate_server.requests.get",
                side_effect=RuntimeError("network failure"),
            ) as mock_get,
            patch("scripts.affiliate_server.stats.increment") as mock_increment,
            patch(
                "scripts.affiliate_server.config",
                new={"google_books_api": {"key": self.API_KEY}},
            ),
        ):
            result = fetch_google_book(self.ISBN)

        assert result is None
        mock_increment.assert_called_once_with("ol.affiliate.google.total_fetch_exceptions")
        assert "network failure" in caplog.text
        assert self.API_KEY not in caplog.text
        assert mock_get.call_args.kwargs["headers"]["X-Goog-Api-Key"] == self.API_KEY
        assert self.API_KEY not in mock_get.call_args.args[0]


class TestStageFromGoogleBooks:
    ISBN: ClassVar[str] = "9780140328721"

    def test_fetch_failure_does_not_count_as_not_found(self):
        with (
            patch("scripts.affiliate_server.fetch_google_book", return_value=None),
            patch("scripts.affiliate_server.stats.increment") as mock_increment,
        ):
            assert stage_from_google_books(self.ISBN) is False

        mock_increment.assert_not_called()

    def test_successful_response_without_match_counts_as_not_found(self):
        with (
            patch("scripts.affiliate_server.fetch_google_book", return_value={"items": []}),
            patch("scripts.affiliate_server.stats.increment") as mock_increment,
        ):
            assert stage_from_google_books(self.ISBN) is False

        mock_increment.assert_called_once_with("ol.affiliate.google.total_items_not_found")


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

    def _load(self, creators: dict | None, legacy: dict | None, google_books: dict | None = None):
        """Run load_config against a synthetic config; return the patched Creators class."""
        cfg: dict[str, Any] = {"http_proxy": "http://user:pass@squid:3128"}
        if creators is not None:
            cfg["amazon_creators_api"] = creators
        if legacy is not None:
            cfg["amazon_api"] = legacy
        if google_books is not None:
            cfg["google_books_api"] = google_books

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

    def test_missing_google_books_key_warns_but_does_not_block_startup(self, caplog):
        with caplog.at_level("WARNING", logger="affiliate-server"):
            assert self._load(self.CREATORS, None).called

        assert "Google Books API key is not configured" in caplog.text

    def test_configured_google_books_key_does_not_warn(self, caplog):
        with caplog.at_level("WARNING", logger="affiliate-server"):
            assert self._load(self.CREATORS, None, {"key": "test-key"}).called

        assert "Google Books API key is not configured" not in caplog.text


def test_product_cache_round_trip_and_expiry(tmp_path):
    cache = Cache()
    cache.setup(f"disk://?directory={tmp_path}")
    product = {"title": "A Book", "isbn_13": ["9780000000002"], "authors": ["Ünï"]}
    async_bridge.run(cache.set("k", product, expire=60))
    assert async_bridge.run(cache.get("k")) == product
    assert async_bridge.run(cache.get("missing")) is None
    async_bridge.run(cache.set("short", product, expire=0.1))
    time.sleep(0.2)
    assert async_bridge.run(cache.get("short")) is None
