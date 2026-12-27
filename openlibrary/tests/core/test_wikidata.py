import json
from datetime import datetime, timedelta
from unittest.mock import patch

import httpx2
import pytest
import web

from openlibrary.core import db, wikidata

EXAMPLE_WIKIDATA_DICT = {
    "id": "Q42",
    "type": "str",
    "labels": {"en": ""},
    "descriptions": {"en": ""},
    "aliases": {"en": [""]},
    "statements": {"": {}},
    "sitelinks": {"": {}},
}


def createWikidataEntity(qid: str = "Q42", expired: bool = False) -> wikidata.WikidataEntity:
    merged_dict = EXAMPLE_WIKIDATA_DICT.copy()
    merged_dict["id"] = qid
    updated_days_ago = wikidata.WIKIDATA_CACHE_TTL_DAYS + 1 if expired else 0
    return wikidata.WikidataEntity.from_dict(merged_dict, datetime.now() - timedelta(days=updated_days_ago))


EXPIRED = "expired"
MISSING = "missing"
VALID_CACHE = ""


@pytest.mark.parametrize(
    (
        "bust_cache",
        "fetch_missing",
        "status",
        "expected_web_call",
        "expected_cache_call",
    ),
    [
        # if bust_cache, always call web, never call cache
        (True, True, VALID_CACHE, True, False),
        (True, False, VALID_CACHE, True, False),
        # if not fetch_missing, only call web when expired
        (False, False, VALID_CACHE, False, True),
        (False, False, EXPIRED, True, True),
        # if fetch_missing, only call web when missing or expired
        (False, True, VALID_CACHE, False, True),
        (False, True, MISSING, True, True),
        (False, True, EXPIRED, True, True),
    ],
)
def test_get_wikidata_entity(
    bust_cache: bool,
    fetch_missing: bool,
    status: str,
    expected_web_call: bool,
    expected_cache_call: bool,
) -> None:
    with (
        patch.object(wikidata, "_get_from_cache") as mock_get_from_cache,
        patch.object(wikidata, "_get_from_web") as mock_get_from_web,
    ):
        if status == EXPIRED:
            mock_get_from_cache.return_value = createWikidataEntity(expired=True)
        elif status == MISSING:
            mock_get_from_cache.return_value = None
        else:
            mock_get_from_cache.return_value = createWikidataEntity()

        wikidata.get_wikidata_entity("Q42", bust_cache=bust_cache, fetch_missing=fetch_missing)
        if expected_web_call:
            mock_get_from_web.assert_called_once()
        else:
            mock_get_from_web.assert_not_called()

        if expected_cache_call:
            mock_get_from_cache.assert_called_once()
        else:
            mock_get_from_cache.assert_not_called()


@pytest.mark.parametrize("error", [httpx2.ConnectError("no DNS"), httpx2.ReadTimeout("too slow")])
def test_get_from_web_returns_none_when_wikidata_is_unreachable(httpx_mock, error: Exception) -> None:
    httpx_mock.add_exception(error)
    assert wikidata._get_from_web("Q42") is None


@pytest.mark.parametrize("response", [{"status_code": 404}, {"status_code": 503}, {"text": "<html>not json</html>"}])
def test_get_from_web_returns_none_on_bad_response(httpx_mock, response: dict) -> None:
    httpx_mock.add_response(**response)
    assert wikidata._get_from_web("Q42") is None


def test_get_from_web_follows_redirects_of_merged_items(httpx_mock) -> None:
    httpx_mock.add_response(url=f"{wikidata.WIKIDATA_API_URL}Q1", status_code=308, headers={"Location": f"{wikidata.WIKIDATA_API_URL}Q42"})
    httpx_mock.add_response(url=f"{wikidata.WIKIDATA_API_URL}Q42", json=EXAMPLE_WIKIDATA_DICT)
    with patch.object(wikidata, "_add_to_cache") as mock_add_to_cache:
        entity = wikidata._get_from_web("Q1")
    assert entity is not None
    assert entity.id == "Q42"
    mock_add_to_cache.assert_called_once_with(entity)


def test_get_wikipedia_link() -> None:
    # Create entity with both English and Spanish Wikipedia links
    entity = createWikidataEntity()
    entity.sitelinks = {
        "enwiki": {"url": "https://en.wikipedia.org/wiki/Example"},
        "eswiki": {"url": "https://es.wikipedia.org/wiki/Ejemplo"},
    }

    # Test getting Spanish link
    assert entity._get_wikipedia_link("es") == (
        "https://es.wikipedia.org/wiki/Ejemplo",
        "es",
    )

    # Test getting English link
    assert entity._get_wikipedia_link("en") == (
        "https://en.wikipedia.org/wiki/Example",
        "en",
    )

    # Test fallback to English when requested language unavailable
    assert entity._get_wikipedia_link("fr") == (
        "https://en.wikipedia.org/wiki/Example",
        "en",
    )

    # Test no links available
    entity_no_links = createWikidataEntity()
    entity_no_links.sitelinks = {}
    assert entity_no_links._get_wikipedia_link() is None

    # Test only non-English link available
    entity_no_english = createWikidataEntity()
    entity_no_english.sitelinks = {"eswiki": {"url": "https://es.wikipedia.org/wiki/Ejemplo"}}
    assert entity_no_english._get_wikipedia_link("es") == (
        "https://es.wikipedia.org/wiki/Ejemplo",
        "es",
    )
    assert entity_no_english._get_wikipedia_link("en") is None


def test_get_statement_values() -> None:
    entity = createWikidataEntity()

    # Test with single value
    entity.statements = {"P2038": [{"value": {"content": "Chris-Wiggins"}}]}
    assert entity._get_statement_values("P2038") == ["Chris-Wiggins"]

    # Test with multiple values
    entity.statements = {
        "P2038": [
            {"value": {"content": "Value1"}},
            {"value": {"content": "Value2"}},
            {"value": {"content": "Value3"}},
        ]
    }
    assert entity._get_statement_values("P2038") == ["Value1", "Value2", "Value3"]

    # Test with missing property
    assert entity._get_statement_values("P9999") == []

    # Test with malformed statement (missing value or content)
    entity.statements = {
        "P2038": [
            {"value": {"content": "Valid"}},
            {"wrong_key": {}},  # Missing 'value'
            {"value": {}},  # Missing 'content'
        ]
    }
    assert entity._get_statement_values("P2038") == ["Valid"]


def test_get_external_profiles() -> None:
    entity = createWikidataEntity()

    # Set up entity with all possible profile types
    entity.statements = {
        "P1960": [{"value": {"content": "scholar123"}}]  # Google Scholar ID
    }
    entity.sitelinks = {
        "enwiki": {"url": "https://en.wikipedia.org/wiki/Example"},
    }

    profiles = entity.get_external_profiles("en")

    assert len(profiles) == 3  # Wikipedia, Wikidata, and Google Scholar

    # Verify Google Scholar profile
    scholar_profile = next(p for p in profiles if p["label"] == "Google Scholar")
    assert scholar_profile["url"] == "https://scholar.google.com/citations?user=scholar123"
    assert scholar_profile["icon_url"] == "/static/images/identifier_icons/google_scholar.svg"

    # Verify Wikipedia profile
    wiki_profile = next(p for p in profiles if p["label"] == "Wikipedia")
    assert wiki_profile["url"] == "https://en.wikipedia.org/wiki/Example"
    assert wiki_profile["icon_url"] == "/static/images/identifier_icons/wikipedia.svg"

    # Verify Wikidata profile
    wikidata_profile = next(p for p in profiles if p["label"] == "Wikidata")
    assert wikidata_profile["url"] == "https://www.wikidata.org/wiki/Q42"
    assert wikidata_profile["icon_url"] == "/static/images/identifier_icons/wikidata.svg"


def test_get_external_profiles_multiple_social() -> None:
    entity = createWikidataEntity()

    # Test with multiple Google Scholar IDs
    entity.statements = {
        "P1960": [
            {"value": {"content": "scholar123"}},
            {"value": {"content": "scholar456"}},
        ]
    }

    profiles = entity.get_external_profiles("en")

    # Filter Google Scholar profiles
    scholar_profiles = [p for p in profiles if p["label"] == "Google Scholar"]
    assert len(scholar_profiles) == 2
    assert {p["url"] for p in scholar_profiles} == {
        "https://scholar.google.com/citations?user=scholar123",
        "https://scholar.google.com/citations?user=scholar456",
    }


def test_get_image_urls() -> None:
    entity = createWikidataEntity()

    # Test with a single image
    entity.statements = {"P18": [{"value": {"content": "Image1.jpg"}}]}
    assert entity.get_image_urls() == ["https://commons.wikimedia.org/wiki/Special:FilePath/Image1.jpg"]

    # Test with multiple images
    entity.statements = {
        "P18": [
            {"value": {"content": "Image2.png"}},
            {"value": {"content": "Image3 with spaces.gif"}},
        ]
    }
    assert entity.get_image_urls() == [
        "https://commons.wikimedia.org/wiki/Special:FilePath/Image2.png",
        "https://commons.wikimedia.org/wiki/Special:FilePath/Image3_with_spaces.gif",
    ]

    # Test with no images
    entity.statements = {}
    assert entity.get_image_urls() == []

    # Test with P18 but malformed statement
    entity.statements = {"P18": [{"invalid_key": "test"}]}
    assert entity.get_image_urls() == []


WIKIDATA_DDL = """
CREATE TABLE wikidata (
    id text not null primary key,
    data json,
    updated timestamp without time zone default CURRENT_TIMESTAMP
);
"""


@pytest.fixture(scope="class")
def wikidata_db():
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(web.config, "db_parameters", {"dbn": "sqlite", "db": ":memory:"})
        db.get_db().query(WIKIDATA_DDL)
        yield


@pytest.mark.usefixtures("wikidata_db")
class TestAddToCache:
    def teardown_method(self):
        db.get_db().query("delete from wikidata")

    def test_add_twice_keeps_one_row_with_latest_values(self):
        first = createWikidataEntity("Q42")
        first._updated = datetime(2030, 1, 1)
        wikidata._add_to_cache(first)

        rows = list(db.get_db().select("wikidata"))
        assert len(rows) == 1
        assert str(rows[0].updated).startswith("2030-01-01")

        second = createWikidataEntity("Q42")
        second.labels = {"en": "Douglas Adams"}
        second._updated = datetime(2030, 2, 2)
        wikidata._add_to_cache(second)

        rows = list(db.get_db().select("wikidata"))
        assert len(rows) == 1
        assert json.loads(rows[0].data)["labels"] == {"en": "Douglas Adams"}
        assert str(rows[0].updated).startswith("2030-02-02")

    def test_other_ids_untouched(self):
        wikidata._add_to_cache(createWikidataEntity("Q1"))
        wikidata._add_to_cache(createWikidataEntity("Q2"))
        wikidata._add_to_cache(createWikidataEntity("Q1"))
        assert sorted(r.id for r in db.get_db().select("wikidata")) == ["Q1", "Q2"]
