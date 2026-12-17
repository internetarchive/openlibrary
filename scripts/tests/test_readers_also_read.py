from unittest.mock import AsyncMock, patch

import pytest

from openlibrary.core.readers_also_read import RebuildConfig, RebuildSummary
from openlibrary.utils.job_metrics import JobMetrics
from scripts.readers_also_read import rebuild

CONFIG = RebuildConfig(min_weighted_entries=2)


@pytest.mark.asyncio
async def test_records_the_rebuild_summary():
    summary = RebuildSummary(eligible_works=10, works_with_related=8, works_with_carousel=6, rows=40)
    metrics = JobMetrics("readers-also-read")

    with patch("scripts.readers_also_read.ReadersAlsoRead.rebuild", AsyncMock(return_value=summary)) as rebuild_table:
        await rebuild(CONFIG, metrics, dry_run=True)

    rebuild_table.assert_awaited_once_with(CONFIG, dry_run=True)
    assert metrics.render().splitlines() == [
        'ol_job_value{cronjob="readers-also-read",name="eligible_works"} 10',
        'ol_job_value{cronjob="readers-also-read",name="works_with_related"} 8',
        'ol_job_value{cronjob="readers-also-read",name="works_with_carousel"} 6',
        'ol_job_value{cronjob="readers-also-read",name="rows"} 40',
    ]
    assert metrics.summary_line().endswith(" dry_run=True")


@pytest.mark.asyncio
async def test_a_skipped_rebuild_records_no_values():
    metrics = JobMetrics("readers-also-read")

    with patch("scripts.readers_also_read.ReadersAlsoRead.rebuild", AsyncMock(return_value=None)):
        await rebuild(CONFIG, metrics)

    assert metrics.render() == ""
    assert metrics.summary_line() == "job_summary job=readers-also-read skipped=True"
