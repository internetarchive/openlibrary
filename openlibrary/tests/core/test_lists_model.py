import asyncio
from datetime import datetime
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest

from openlibrary.core import cache, infobase_async
from openlibrary.core.jinja import render_jinja_macro
from openlibrary.core.lists.model import List, Seed, ThingReferenceDict, get_patron_showcase_async, get_work_keys_async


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


def test_unnamed_list_is_named_when_shown_not_in_the_shared_cache(monkeypatch, request_context_fixture):
    """Readers in every language share the cached showcase, so it can't hold a translated name."""
    request_context_fixture(lang="en")
    stored = AsyncMock()
    monkeypatch.setattr(cache, "shared_get_multi", AsyncMock(return_value={}))
    monkeypatch.setattr(cache, "shared_set_multi", stored)

    showcase = asyncio.run(get_patron_showcase_async({"key": "/people/ann/lists/OL1L", "seeds": []}))

    ((entries, _ttl), _kwargs) = stored.await_args
    assert [entry["title"] for entry in entries.values()] == [""]
    html = render_jinja_macro("lists/list_follow.html.jinja", "list_card", card={"showcase": showcase, "url": "/x", "owner": None}, current_user_key=None)
    assert 'title="Unnamed List">Unnamed List<' in html
