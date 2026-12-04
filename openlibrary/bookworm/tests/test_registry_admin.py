from unittest.mock import AsyncMock

import pytest

from openlibrary.bookworm import registry_admin
from openlibrary.bookworm.registry import FeedRegistry


def feed(id, provider_name, feed_type="opds", **data):
    return FeedRegistry(id=id, provider_name=provider_name, feed_type=feed_type, url=f"https://{provider_name}/", data=data)


@pytest.fixture
def helpers(monkeypatch):
    mocks = {name: AsyncMock() for name in ("fetch_all", "fetch_one", "fetch_val")}
    for name, mock in mocks.items():
        monkeypatch.setattr(registry_admin, name, mock)
    return mocks


@pytest.mark.asyncio
async def test_list_feeds_parses_the_rows(helpers):
    helpers["fetch_all"].return_value = [{"id": 4, "provider_name": "lenny", "feed_type": "opds", "url": "u", "data": '{"status": "pending"}'}]
    [got] = await registry_admin.list_feeds()
    assert (got.id, got.status) == (4, "pending")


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


@pytest.mark.asyncio
async def test_get_feed_parses_the_row(helpers):
    helpers["fetch_one"].return_value = {"id": 4, "provider_name": "lenny", "feed_type": "opds", "url": "u", "data": "{}"}
    assert (await registry_admin.get_feed(4)).id == 4
    assert helpers["fetch_one"].call_args.args[1] == {"id": 4}
    helpers["fetch_one"].return_value = None
    assert await registry_admin.get_feed(5) is None


@pytest.mark.asyncio
async def test_reset_feed_empties_the_batch_and_rewinds_the_cursor(helpers):
    helpers["fetch_val"].return_value = 12
    assert await registry_admin.reset_feed(feed(3, "gutenberg")) == 12
    query, params = helpers["fetch_val"].call_args.args
    # The oldest batch of the feed's name, as harvesting and find_batches use; the batch row is kept.
    assert "SELECT id FROM import_batch WHERE name = %(batch_name)s ORDER BY id LIMIT 1" in query
    assert "DELETE FROM import_item WHERE batch_id IN (SELECT id FROM batch)" in query
    assert "DELETE FROM import_batch" not in query
    # Merged into data, so the connector config is kept.
    assert "last_updated = NULL, data = data || %(flag)s" in query
    assert (params["batch_name"], params["id"], params["flag"].obj) == ("gutenberg-opds", 3, {"force_full_reimport": True})
