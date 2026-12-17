"""Rebuild the "Readers also read" table.

Run it nightly as the readers-also-read CronJob, or by hand to rebuild now.
With --dry-run it prints the coverage numbers without writing anything:

    python scripts/readers_also_read.py --ol-config conf/openlibrary.yml --dry-run

A dry run builds temporary tables, so it needs a writable database, not a read replica.
"""

import logging

from openlibrary.config import load_config
from openlibrary.core import async_db
from openlibrary.core.readers_also_read import ReadersAlsoRead, RebuildConfig
from openlibrary.utils.job_metrics import JobMetrics
from scripts.solr_builder.solr_builder.fn_to_cli import FnToCLI

_DEFAULTS = RebuildConfig()


async def rebuild(config: RebuildConfig, metrics: JobMetrics, dry_run: bool = False) -> None:
    summary = await ReadersAlsoRead.rebuild(config, dry_run=dry_run)
    if summary is None:
        metrics.summary(skipped=True)
        return
    metrics.set("eligible_works", summary.eligible_works)
    metrics.set("works_with_related", summary.works_with_related)
    metrics.set("works_with_carousel", summary.works_with_carousel)
    metrics.set("rows", summary.rows)
    if dry_run:
        metrics.summary(dry_run=True)


async def main(
    ol_config: str | None = None,
    min_weighted_entries: float = _DEFAULTS.min_weighted_entries,
    max_books_per_reader: int = _DEFAULTS.max_books_per_reader,
    want_to_read_weight: float = _DEFAULTS.want_to_read_weight,
    list_weight: float = _DEFAULTS.list_weight,
    min_list_owners: int = _DEFAULTS.min_list_owners,
    include_private_reading_logs: bool = _DEFAULTS.include_private_reading_logs,
    max_runtime_minutes: float = _DEFAULTS.max_runtime_minutes,
    dry_run: bool = False,
) -> None:
    """
    Rebuild the "Readers also read" table now.

    :param ol_config: Path to openlibrary.yml; without it, settings come from OL_* env vars
    :param min_weighted_entries: Score only works with at least this many weighted reading log and list entries
    :param max_books_per_reader: Leave out readers who have logged more books than this
    :param want_to_read_weight: How much a Want to Read entry counts next to Already Read (1.0)
    :param list_weight: How much being on a list counts next to Already Read (1.0). 0 leaves lists out
    :param min_list_owners: Count lists toward a pair only once lists by at least this many people share it
    :param include_private_reading_logs: Also count readers whose reading log is private
    :param max_runtime_minutes: Roll back and stop if the rebuild takes longer than this
    :param dry_run: Print the coverage numbers, then roll back instead of writing
    """
    logging.basicConfig(level=logging.INFO)
    load_config(ol_config)
    config = RebuildConfig(
        min_weighted_entries=min_weighted_entries,
        max_books_per_reader=max_books_per_reader,
        want_to_read_weight=want_to_read_weight,
        list_weight=list_weight,
        min_list_owners=min_list_owners,
        include_private_reading_logs=include_private_reading_logs,
        max_runtime_minutes=max_runtime_minutes,
    )
    with JobMetrics("readers-also-read") as metrics:
        try:
            await rebuild(config, metrics, dry_run=dry_run)
        finally:
            await async_db.close_pool()


if __name__ == "__main__":
    FnToCLI(main).run()
