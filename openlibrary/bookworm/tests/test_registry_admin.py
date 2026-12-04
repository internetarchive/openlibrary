from unittest.mock import AsyncMock

import pytest

from openlibrary.bookworm import registry_admin
from openlibrary.bookworm.registry import FeedRegistry


def feed(id, provider_name, feed_type="opds", **data):
    return FeedRegistry(id=id, provider_name=provider_name, feed_type=feed_type, url=f"https://{provider_name}/", data=data)


@pytest.fixture
def helpers(monkeypatch):
    mocks = {name: AsyncMock() for name in ("fetch_all",)}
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
