from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from scripts.monitoring.solr_updater_monitor import get_solr_updater_events
from scripts.monitoring.utils import GraphiteEvent


@pytest.mark.asyncio
async def test_get_solr_updater_events(httpx_mock):
    """Test that solr updater lag is calculated correctly from ISO timestamps."""
    # Mock bash_run to return a fixed offset
    mock_bash_result = MagicMock()
    mock_bash_result.stdout = "2026-02-02:661542787\n"

    # Mock httpx response with ISO timestamp
    # Last processed: 2026-02-02 23:47:56 UTC
    for _ in range(2):  # Two calls: one for solr, one for solr_next
        httpx_mock.add_response(
            url="http://localhost:7000/openlibrary.org/log/2026-02-02:661542787?limit=1",
            json={
                "data": [
                    {
                        "action": "store.put",
                        "site": "openlibrary.org",
                        "timestamp": "2026-02-02T23:47:56.756852",
                        "data": {},
                    }
                ],
                "offset": "2026-02-02:661543070",
            },
        )

    # Mock time.time() to return "now": 2026-02-02 23:57:56 UTC (10 minutes after last processed)
    # Parse the ISO timestamp to get the exact epoch
    last_processed = datetime.fromisoformat("2026-02-02T23:47:56.756852")
    last_processed_epoch = int(last_processed.timestamp())
    now_epoch = last_processed_epoch + 600  # 10 minutes = 600 seconds later

    with (
        patch(
            "scripts.monitoring.solr_updater_monitor.bash_run",
            return_value=mock_bash_result,
        ),
        patch(
            "scripts.monitoring.solr_updater_monitor.time.time",
            return_value=now_epoch,
        ),
    ):
        events = await get_solr_updater_events(solr_next=False)
        assert events == [GraphiteEvent(path="stats.ol.solr.solr_updater_lag", value=600, timestamp=now_epoch)]

        events = await get_solr_updater_events(solr_next=True)
        assert events == [GraphiteEvent(path="stats.ol.solr_next.solr_updater_lag", value=600, timestamp=now_epoch)]


@pytest.mark.asyncio
async def test_get_solr_updater_events_from_transactions_offset():
    """With the transactions source, the lag comes from the offset file's indexed_through."""
    mock_bash_result = MagicMock()
    mock_bash_result.stdout = '{"transaction": 1234, "force_update": 7, "indexed_through": "2026-02-02T23:47:56Z"}\n'
    now_epoch = int(datetime.fromisoformat("2026-02-02T23:47:56Z").timestamp()) + 600

    with (
        patch("scripts.monitoring.solr_updater_monitor.bash_run", return_value=mock_bash_result),
        patch("scripts.monitoring.solr_updater_monitor.time.time", return_value=now_epoch),
    ):
        events = await get_solr_updater_events(solr_next=False)
    assert events == [GraphiteEvent(path="stats.ol.solr.solr_updater_lag", value=600, timestamp=now_epoch)]


@pytest.mark.asyncio
async def test_get_solr_updater_events_with_latest_transaction():
    """With latest_transaction saved, the updater's position and the newest transaction id are sent too."""
    mock_bash_result = MagicMock()
    mock_bash_result.stdout = '{"transaction": 1234, "force_update": 7, "indexed_through": "2026-02-02T23:47:56Z", "latest_transaction": 1300}\n'
    now_epoch = int(datetime.fromisoformat("2026-02-02T23:47:56Z").timestamp()) + 600

    with (
        patch("scripts.monitoring.solr_updater_monitor.bash_run", return_value=mock_bash_result),
        patch("scripts.monitoring.solr_updater_monitor.time.time", return_value=now_epoch),
    ):
        events = await get_solr_updater_events(solr_next=True)
    assert events == [
        GraphiteEvent(path="stats.ol.solr_next.solr_updater_lag", value=600, timestamp=now_epoch),
        GraphiteEvent(path="stats.ol.solr_next.solr_updater_transaction", value=1234, timestamp=now_epoch),
        GraphiteEvent(path="stats.ol.solr_next.solr_updater_latest_transaction", value=1300, timestamp=now_epoch),
    ]


@pytest.mark.asyncio
async def test_get_solr_updater_events_without_indexed_through():
    mock_bash_result = MagicMock()
    mock_bash_result.stdout = '{"transaction": 1234, "force_update": 7}\n'
    with (
        patch("scripts.monitoring.solr_updater_monitor.bash_run", return_value=mock_bash_result),
        pytest.raises(ValueError, match="indexed_through"),
    ):
        await get_solr_updater_events(solr_next=False)
