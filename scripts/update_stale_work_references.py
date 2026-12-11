#!/usr/bin/env python3
"""
PYTHONPATH=. python ./scripts/update_stale_work_references.py [--ol-config /olsystem/etc/openlibrary.yml]
"""

import logging

from infogami import config  # noqa: F401 side effects may be needed
from openlibrary.core.models import Work
from openlibrary.setup import setup_for_script
from scripts.solr_builder.solr_builder.fn_to_cli import FnToCLI


def main(ol_config: str | None = None, days=1, skip=7):
    logging.basicConfig(level=logging.INFO)
    setup_for_script(ol_config)
    Work.resolve_redirects_bulk(batch_size=1000, days=days, grace_period_days=skip, test=False)


if __name__ == "__main__":
    FnToCLI(main).run()
