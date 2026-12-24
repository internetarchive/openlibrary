from datetime import datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from openlibrary.core import infobase_async
from openlibrary.core.lists import model as list_model
from openlibrary.core.lists.model import List, Seed, ThingReferenceDict, get_list_cards, get_list_summaries, get_work_keys_async

if TYPE_CHECKING:
    from openlibrary.core.stored_documents import StoredUser


def test_seed_with_string():
    lst = List(None, "/list/OL1L", None)
    seed = Seed(lst, "subject/Politics and government")
    assert seed._list == lst
    assert seed.value == "subject/Politics and government"
    assert seed.key == "subject/Politics and government"
    assert seed.type == "subject"


def test_seed_with_nonstring():
    lst = List(None, "/list/OL1L", None)
    not_a_string = cast(ThingReferenceDict, {"key": "not_a_string.key"})
    seed = Seed.from_json(lst, not_a_string)
    assert seed._list == lst
    assert seed.key == "not_a_string.key"
    assert hasattr(seed, "type") is False


def test_seed_from_json_with_blank_key():
    """Test that Seed.from_json rejects blank keys.

    Attempting to create a Seed with a blank key
    should raise a ValueError.
    """
    lst = List(None, "/list/OL1L", None)

    # Blank keys should now raise ValueError
    with pytest.raises(ValueError, match="Seed key cannot be empty"):
        Seed.from_json(lst, {"key": ""})


def test_seed_from_json_with_valid_key():
    """Test that Seed.from_json works correctly with valid keys."""
    lst = List(None, "/list/OL1L", None)
    seed = Seed.from_json(lst, {"key": "/books/OL1M"})
    assert seed.key == "/books/OL1M"


def test_list_add_seed_with_blank_key():
    """Test that List.add_seed rejects seeds with blank keys.

    Add_seed should validate that the seed key is
    non-empty before adding it to the list.
    """
    # Create a mock list with seeds
    lst = List(
        None,
        "/people/test/lists/OL1L",
        {
            "key": "/people/test/lists/OL1L",
            "type": {"key": "/type/list"},
            "name": "Test List",
            "seeds": [],
        },
    )

    # Blank keys should now raise ValueError
    with pytest.raises(ValueError, match="Seed key cannot be empty"):
        lst.add_seed({"key": ""})


def test_list_add_seed_with_blank_annotated_seed():
    """Test that List.add_seed rejects AnnotatedSeedDict with blank keys.

    Tests that AnnotatedSeedDict (which has 'thing' and 'notes' keys)
    with blank keys are also properly rejected.
    """
    # Create a mock list with seeds
    lst = List(
        None,
        "/people/test/lists/OL1L",
        {
            "key": "/people/test/lists/OL1L",
            "type": {"key": "/type/list"},
            "name": "Test List",
            "seeds": [],
        },
    )

    # AnnotatedSeedDict with blank key should raise ValueError
    with pytest.raises(ValueError, match="Seed key cannot be empty"):
        lst.add_seed({"thing": {"key": ""}, "notes": "some notes"})


class TestListCard:
    """`List.card` only reads plain attributes, so a stand-in for the list is enough."""

    @staticmethod
    def _preview(viewer=None, *, owner_name="Jane", description="", cover=None):
        owner = SimpleNamespace(key="/people/jane", name=owner_name)
        lst = SimpleNamespace(
            key="/people/jane/lists/OL1L",
            name="Dogs",
            seeds=[object(), object()],
            last_modified=datetime(2020, 1, 15),
            description=description,
            get_owner=lambda: owner,
            get_cover=lambda: cover,
            get_default_cover=lambda: None,
        )
        return List.card(cast(List, lst), viewer)

    def test_values(self):
        preview = self._preview("/people/bob", description="**bold**")
        assert preview.key == "/people/jane/lists/OL1L"
        assert preview.name == "Dogs"
        assert preview.cover_url == "/static/images/icons/avatar_book-sm.png"
        assert (preview.owner_key, preview.owner_name, preview.is_owner) == ("/people/jane", "Jane", False)
        assert preview.item_count == 2
        assert preview.modified == "January 15, 2020"
        assert "<strong>bold</strong>" in preview.description_html

    def test_cover_url_comes_from_the_cover(self):
        cover = SimpleNamespace(url=lambda size: f"/covers/{size}.jpg")
        assert self._preview(cover=cover).cover_url == "/covers/M.jpg"

    def test_viewer_is_the_owner(self):
        assert self._preview("/people/jane").is_owner
        assert not self._preview(None).is_owner

    def test_owner_name_is_truncated_for_the_byline(self):
        assert self._preview(owner_name="N" * 60).owner_name == "N" * 40 + "..."

    def test_no_description(self):
        assert self._preview().description_html == ""


@pytest.mark.asyncio
async def test_get_work_keys_async(monkeypatch):
    docs = {
        "/people/a/lists/OL1L": {
            "type": {"key": "/type/list"},
            "seeds": [
                {"key": "/works/OL1W"},
                "subject:fiction",
                {"key": "/books/OL1M"},
                {"thing": {"key": "/books/OL2M"}, "notes": "annotated"},
                {"key": "/authors/OL1A"},
                {"key": "/books/OL3M"},
            ],
        },
        "/books/OL1M": {"works": [{"key": "/works/OL10W"}]},
        "/books/OL2M": {"works": [{"key": "/works/OL20W"}]},
        "/books/OL3M": {},
        "/people/a/lists/OL2L": {"type": {"key": "/type/redirect"}, "location": "/people/a/lists/OL1L"},
    }

    async def get_many(keys):
        return {key: docs[key] for key in keys if key in docs}

    monkeypatch.setattr(infobase_async, "get_many", get_many)
    assert await get_work_keys_async("/people/a/lists/OL1L", 0, 100) == ["/works/OL1W", "/works/OL10W", "/works/OL20W", "/books/OL3M"]
    assert await get_work_keys_async("/people/a/lists/OL1L", 1, 2) == ["/works/OL10W", "/works/OL20W"]
    assert await get_work_keys_async("/people/a/lists/OL2L", 0, 100) == []
    assert await get_work_keys_async("/people/a/lists/OL9L", 0, 100) == []


@pytest.mark.asyncio
async def test_list_summaries_date_each_list_by_its_latest_seed(monkeypatch):
    docs = {
        "/people/a/lists/OL1L": {
            "key": "/people/a/lists/OL1L",
            "type": {"key": "/type/list"},
            "name": "My list / <b>?",
            "seeds": [{"key": "/works/OL1W"}, {"thing": {"key": "/works/OL2W"}, "notes": "n"}, "subject:love", {"key": "/works/OL404W"}],
        },
        "/lists/OL2L": {"key": "/lists/OL2L", "type": {"key": "/type/list"}},
        "/lists/OL3L": {"key": "/lists/OL3L", "type": {"key": "/type/delete"}},
        "/series/OL1L": {"key": "/series/OL1L", "type": {"key": "/type/series"}, "name": "A series"},
        "/series/OL2L": {"key": "/series/OL2L", "type": {"key": "/type/series"}, "name": "Empty"},
    }
    asked = []

    async def get_many(keys):
        return {key: docs[key] for key in keys if key in docs}

    async def get_last_modified(keys):
        asked.append(keys)
        return {
            "/works/OL1W": datetime(2024, 1, 1),
            "/works/OL2W": datetime(2025, 1, 1, microsecond=5),
            "/works/OL3W": datetime(2022, 1, 1),
            "/works/OL4W": datetime(2023, 1, 1),
        }

    async def get_referrers(keys, type_key, name, limit):
        assert (keys, type_key, name, limit) == (["/series/OL1L", "/series/OL2L"], "/type/work", "series.series", 100)
        return {"/series/OL1L": ["/works/OL3W", "/works/OL4W"]}

    monkeypatch.setattr(infobase_async, "get_many", get_many)
    monkeypatch.setattr(infobase_async, "get_last_modified", get_last_modified)
    monkeypatch.setattr(infobase_async, "get_referrers", get_referrers)

    summaries = await get_list_summaries(["/series/OL1L", "/series/OL2L", "/people/a/lists/OL1L", "/lists/OL2L", "/lists/OL3L", "/lists/OL9L"])

    assert summaries == [
        {"url": "/series/OL1L", "full_url": "/series/OL1L/A_series", "name": "A series", "seed_count": 2, "last_update": "2023-01-01T00:00:00"},
        {"url": "/series/OL2L", "full_url": "/series/OL2L/Empty", "name": "Empty", "seed_count": 0, "last_update": None},
        {
            "url": "/people/a/lists/OL1L",
            "full_url": "/people/a/lists/OL1L/My_list_b",
            "name": "My list / <b>?",
            "seed_count": 4,
            "last_update": "2025-01-01T00:00:00.000005",
        },
        {"url": "/lists/OL2L", "full_url": "/lists/OL2L/unnamed", "name": "", "seed_count": 0, "last_update": None},
    ]
    assert asked == [{"/works/OL1W", "/works/OL2W", "/works/OL3W", "/works/OL4W", "/works/OL404W"}]


def _doc(key, type_, **fields):
    return {"key": key, "type": {"key": f"/type/{type_}"}, "last_modified": {"type": "/type/datetime", "value": "2020-01-15T00:00:00"}, **fields}


# Outside the tests, whose bodies mypy skips, so it checks the field names
JANE: StoredUser = {
    "key": "/people/jane",
    "type": {"key": "/type/user"},
    "last_modified": {"type": "/type/datetime", "value": "2020-01-15T00:00:00"},
    "displayname": "Jane D",
}


@pytest.fixture
def stored(monkeypatch):
    """Store documents and series works for `get_list_cards`; returns the function that does it, and the keys asked for."""
    docs: dict[str, dict] = {}
    series_works: dict[str, list[str]] = {}
    asked: list[set[str]] = []

    async def get_many(keys):
        asked.append(set(keys))
        return {key: docs[key] for key in keys if key in docs}

    async def get_referrers(keys, type_key, name, limit):
        return {key: series_works[key] for key in keys if key in series_works}

    monkeypatch.setattr(infobase_async, "get_many", get_many)
    monkeypatch.setattr(infobase_async, "get_referrers", get_referrers)

    def store(*documents, series=None):
        docs.update({doc["key"]: doc for doc in documents})
        series_works.update(series or {})
        return asked

    return store


@pytest.mark.asyncio
async def test_list_cards(stored, request_context_fixture):
    asked = stored(
        JANE,
        _doc("/people/bob", "user"),
        _doc("/people/bob/lists/OL7L", "list"),
        _doc(
            "/people/jane/lists/OL1L",
            "list",
            name="Dogs",
            description={"type": "/type/text", "value": "**bold**"},
            seeds=[{"key": "/works/OL1W"}, {"thing": {"key": "/books/OL2M"}, "notes": "n"}, {"key": "/authors/OL3A"}],
        ),
        _doc("/lists/OL2L", "list", description="plain", seeds=[{"key": "/authors/OL3A"}]),
        _doc("/lists/OL3L", "list", cover=99, seeds=[{"key": "/authors/OL3A"}]),
        _doc("/lists/OL4L", "delete"),
        _doc("/people/gone/lists/OL5L", "list", seeds=[{"key": "/works/OL404W"}]),
        _doc("/works/OL1W", "work", covers=[-1, None]),
        _doc("/books/OL2M", "edition", covers=[-1, 22]),
        _doc("/authors/OL3A", "author", photos=[33]),
    )

    keys = ["/people/jane/lists/OL1L", "/lists/OL2L", "/lists/OL3L", "/lists/OL4L", "/people/gone/lists/OL5L", "/lists/OL6L", "/people/bob/lists/OL7L"]
    jane, plain, own_cover, gone, bob = await get_list_cards(keys, "/people/jane")

    assert (jane.key, jane.name, jane.item_count, jane.modified) == ("/people/jane/lists/OL1L", "Dogs", 3, "January 15, 2020")
    assert (jane.owner_key, jane.owner_name, jane.is_owner) == ("/people/jane", "Jane D", True)
    assert jane.cover_url.endswith("/b/id/22-M.jpg")
    assert "<strong>bold</strong>" in jane.description_html
    assert "<p>plain" in plain.description_html
    assert own_cover.description_html == ""
    assert (plain.owner_key, plain.is_owner, plain.name) == (None, False, "")
    assert plain.cover_url.endswith("/b/id/33-M.jpg")
    assert own_cover.cover_url.endswith("/b/id/99-M.jpg")
    assert (gone.owner_key, gone.cover_url) == (None, "/static/images/icons/avatar_book-sm.png")
    assert (bob.owner_name, bob.item_count) == ("bob", 0)
    assert len(asked) == 2


@pytest.mark.asyncio
async def test_a_series_card_takes_the_cover_of_its_first_volume(stored, request_context_fixture):
    def work(key, position, cover):
        return _doc(key, "work", covers=[cover], series=[{"series": {"key": "/series/OL9L"}}, {"series": {"key": "/series/OL1L"}, "position": position}])

    stored(
        _doc("/series/OL1L", "series", name="Oz"),
        work("/works/OL1W", "10", 10),
        work("/works/OL2W", "2", 2),
        _doc("/works/OL3W", "work", covers=[3], series=[]),
        series={"/series/OL1L": ["/works/OL1W", "/works/OL2W", "/works/OL3W", "/works/OL404W"]},
    )

    (card,) = await get_list_cards(["/series/OL1L"])

    assert card.cover_url.endswith("/b/id/2-M.jpg")
    assert card.item_count == 2


@pytest.mark.asyncio
async def test_only_a_lists_first_seeds_are_loaded_for_its_card(stored, request_context_fixture):
    asked = stored(_doc("/lists/OL1L", "list", seeds=[{"key": f"/works/OL{i}W"} for i in range(1, 500)]))

    (card,) = await get_list_cards(["/lists/OL1L"])

    assert card.item_count == 499
    assert asked[1] == {f"/works/OL{i}W" for i in range(1, list_model.CARD_COVER_SEEDS + 1)}


@pytest.mark.asyncio
async def test_a_subject_seeds_cover_comes_from_solr(stored, request_context_fixture, monkeypatch):
    asked = []

    async def get_subject_async(key, **kwargs):
        asked.append(key)
        return SimpleNamespace(get_default_cover=lambda: SimpleNamespace(id=44))

    monkeypatch.setattr(list_model, "get_subject_async", get_subject_async)
    stored(_doc("/lists/OL1L", "list", seeds=["subject:love", "person:frodo"]), _doc("/lists/OL2L", "list", seeds=["person:frodo"]))

    cards = await get_list_cards(["/lists/OL1L", "/lists/OL2L"])

    assert all(card.cover_url.endswith("/b/id/44-M.jpg") for card in cards)
    assert asked == ["/subjects/love", "/subjects/person:frodo"]
