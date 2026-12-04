from unittest.mock import AsyncMock

import pytest
from psycopg.errors import UniqueViolation
from pydantic import ValidationError

from openlibrary.bookworm import registry_admin
from openlibrary.bookworm.registry import FeedRegistry
from openlibrary.bookworm.registry_admin import FeedForm

FORM = FeedForm(provider_name="lenny", url="https://lenny.example/opds", status="active", id_strategy="self_link", cursor_style="modified_since")


def feed(id, provider_name, feed_type="opds", **data):
    return FeedRegistry(id=id, provider_name=provider_name, feed_type=feed_type, url=f"https://{provider_name}/", data=data)


@pytest.fixture
def helpers(monkeypatch):
    mocks = {name: AsyncMock() for name in ("execute", "fetch_all", "fetch_one", "fetch_val")}
    for name, mock in mocks.items():
        monkeypatch.setattr(registry_admin, name, mock)
    return mocks


def test_form_strips_text_and_refuses_unknown_choices():
    assert FeedForm(provider_name=" lenny ", url=" https://l/ ").provider_name == "lenny"
    for field in ("feed_type", "id_strategy", "cursor_style", "status"):
        with pytest.raises(ValidationError):
            FeedForm(provider_name="lenny", url="https://l/", **{field: "nonsense"})
    with pytest.raises(ValidationError):
        FeedForm(provider_name="  ", url="https://l/")


def test_form_from_a_feed_reads_its_config_and_defaults():
    form = FeedForm.from_feed(feed(1, "bwb"))
    assert (form.status, form.id_strategy, form.cursor_style) == ("active", "isbn", "client")


@pytest.mark.asyncio
async def test_get_feed_parses_the_row(helpers):
    helpers["fetch_one"].return_value = {"id": 4, "provider_name": "lenny", "feed_type": "opds", "url": "u", "data": '{"status": "pending"}'}
    got = await registry_admin.get_feed(4)
    assert (got.id, got.status) == (4, "pending")
    assert helpers["fetch_one"].call_args.args[1] == {"id": 4}
    helpers["fetch_one"].return_value = None
    assert await registry_admin.get_feed(5) is None


@pytest.mark.asyncio
async def test_create_upserts_nothing_over_an_existing_feed(helpers):
    helpers["fetch_val"].return_value = None
    assert await registry_admin.create_feed(FORM) is None
    query, params = helpers["fetch_val"].call_args.args
    assert "ON CONFLICT (provider_name, url) DO NOTHING RETURNING id" in query
    assert params["data"].obj == {"status": "active", "id_strategy": "self_link", "cursor_style": "modified_since"}


@pytest.mark.asyncio
async def test_update_merges_config_into_the_data_blob(helpers):
    assert await registry_admin.update_feed(4, FORM) is True
    query, params = helpers["execute"].call_args.args
    # Merged, not replaced, so config the form doesn't show (local_id_is_ol_edition) survives.
    assert "data = data || %(data)s" in query
    assert params["id"] == 4


@pytest.mark.asyncio
async def test_update_reports_a_duplicate(helpers):
    helpers["execute"].side_effect = UniqueViolation()
    assert await registry_admin.update_feed(4, FORM) is False


@pytest.mark.asyncio
async def test_find_batches_matches_each_feed_to_its_batch(helpers):
    helpers["fetch_all"].return_value = [
        {"batch_id": 10, "name": "gutenberg-opds", "status": "created", "count": 5},
        {"batch_id": 10, "name": "gutenberg-opds", "status": "failed", "count": 2},
        # A later batch of the same name is not the one harvesting writes to.
        {"batch_id": 12, "name": "gutenberg-opds", "status": "pending", "count": 9},
        # A batch with no items yet.
        {"batch_id": 11, "name": "bookdash-feed", "status": None, "count": 0},
    ]
    feeds = [feed(1, "gutenberg"), feed(2, "bookdash", feed_type="bookdash"), feed(3, "never_harvested")]
    batches = await registry_admin.find_batches(feeds)
    assert batches[1] == {"batch_id": 10, "name": "gutenberg-opds", "status_counts": {"created": 5, "failed": 2}}
    assert batches[2] == {"batch_id": 11, "name": "bookdash-feed", "status_counts": {}}
    assert 3 not in batches
    assert helpers["fetch_all"].call_args.args[1] == {"names": ["gutenberg-opds", "bookdash-feed", "never_harvested-opds"]}


@pytest.mark.asyncio
async def test_find_batches_of_no_feeds_runs_no_query(helpers):
    assert await registry_admin.find_batches([]) == {}
    helpers["fetch_all"].assert_not_called()
