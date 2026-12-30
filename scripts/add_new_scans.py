#!/usr/bin/env python

import argparse
import datetime as dt

import _init_path  # noqa: F401 Imported for its side effect of setting PYTHONPATH

from openlibrary.config import load_config
from openlibrary.core.ia import get_candidate_ocaids
from openlibrary.core.imports import Batch
from openlibrary.utils.job_metrics import JobMetrics


def add_new_scans(date: dt.date, metrics: JobMetrics) -> None:
    items = list(get_candidate_ocaids(date))
    batch_name = f"new-scans-{date.year:04}{date.month:02}"
    batch = Batch.find(batch_name) or Batch.new(batch_name)
    batch.add_items(items)
    metrics.inc("items", len(items))
    metrics.summary(date=date)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Adds the archive.org scans with MARC records finalized on one day to that month's new-scans import batch.")
    parser.add_argument("openlibrary_config", nargs="?", help="Path to openlibrary.yml; without it, settings come from OL_* env vars")
    yesterday = dt.datetime.now(dt.UTC).date() - dt.timedelta(days=1)
    parser.add_argument("--date", type=dt.date.fromisoformat, default=yesterday, help="Day the scans were finalized (YYYY-MM-DD); default yesterday")
    args = parser.parse_args()
    load_config(args.openlibrary_config)
    with JobMetrics("import-new-scans") as metrics:
        add_new_scans(args.date, metrics)
