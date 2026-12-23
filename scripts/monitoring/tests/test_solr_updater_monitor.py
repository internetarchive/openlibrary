from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from scripts.monitoring.solr_updater_monitor import get_solr_updater_events
from scripts.monitoring.utils import GraphiteEvent


@pytest.mark.asyncio
async def test_get_solr_updater_events_from_transactions_offset():
    """The lag comes from the offset file's indexed_through."""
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


@pytest.mark.asyncio
async def test_get_solr_updater_events_before_the_first_batch():
    """A start point written by hand isn't an offset yet, so there's nothing to report."""
    mock_bash_result = MagicMock()
    mock_bash_result.stdout = "2026-12-01:0\n"
    with patch("scripts.monitoring.solr_updater_monitor.bash_run", return_value=mock_bash_result):
        assert await get_solr_updater_events(solr_next=True) == []
