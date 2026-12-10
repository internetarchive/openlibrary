from unittest.mock import Mock, patch

import pytest
import requests

from scripts.solr_updater.solr_updater import post_status

PROGRESS = {
    "transaction": 4242,
    "force_update": 0,
    "indexed_through": "2026-12-10T23:08:00+00:00",
    "latest_transaction": 4242,
    "updated_at": "2026-12-10T23:10:00+00:00",
    "backlog_shrink_rate": None,
}


@pytest.mark.asyncio
async def test_post_status_sends_the_progress_with_the_secret():
    response = Mock()
    with patch("scripts.solr_updater.solr_updater.requests.post", return_value=response) as post:
        await post_status("https://openlibrary.org/", "s3cret", PROGRESS)

    post.assert_called_once_with(
        "https://openlibrary.org/search/status.json",
        headers={"Authorization": "Bearer s3cret"},
        json=PROGRESS,
        timeout=10,
    )
    response.raise_for_status.assert_called_once_with()


@pytest.mark.asyncio
async def test_post_status_keeps_indexing_when_open_library_is_unreachable():
    with (
        patch("scripts.solr_updater.solr_updater.requests.post", side_effect=requests.ConnectionError("down")),
        patch("scripts.solr_updater.solr_updater.logger.warning") as warning,
    ):
        await post_status("https://openlibrary.org/", "s3cret", PROGRESS)

    warning.assert_called_once()
