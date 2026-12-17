#!/usr/bin/env python

import argparse
import sys

import _init_path  # noqa: F401 Imported for its side effect of setting PYTHONPATH

from openlibrary.admin import stats

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Stores the counts for the /stats page.")
    parser.add_argument("openlibrary_config", nargs="?", help="Path to openlibrary.yml; without it, settings come from OL_* env vars")
    parser.add_argument("--days", type=int, default=1, help="Days to count, back from today; 1 also sends the hourly participation scores")
    args = parser.parse_args()
    sys.exit(stats.main(args.openlibrary_config, args.days))
