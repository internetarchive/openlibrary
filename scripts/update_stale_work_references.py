#!/usr/bin/env python3
"""
PYTHONPATH=. python ./scripts/update_stale_work_references.py [/olsystem/etc/openlibrary.yml]
"""

import argparse
import logging

from infogami import config  # noqa: F401 side effects may be needed
from openlibrary.core.models import Work
from openlibrary.setup import setup_for_script
from openlibrary.utils.job_metrics import JobMetrics


def main(ol_config: str | None = None, days=1, skip=7):
    logging.basicConfig(level=logging.INFO)
    setup_for_script(ol_config)
    with JobMetrics("resolve-redirects") as metrics:
        processed, fixed = Work.resolve_redirects_bulk(batch_size=1000, days=days, grace_period_days=skip, test=False)
        metrics.inc("processed", processed)
        metrics.inc("fixed", fixed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Re-points reading log, ratings, notes, observations and best-book rows at the work a merged work redirects to.")
    parser.add_argument("ol_config", nargs="?", help="Path to openlibrary.yml; without it, settings come from OL_* env vars")
    parser.add_argument("--days", type=int, default=1, help="Days of merges to cover, ending --skip days ago; 0 covers every merge since 2017")
    parser.add_argument("--skip", type=int, default=7, help="Leave merges from the last this many days alone")
    args = parser.parse_args()
    main(args.ol_config, args.days, args.skip)
