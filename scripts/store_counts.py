#!/usr/bin/env python

import sys

import _init_path  # noqa: F401 Imported for its side effect of setting PYTHONPATH

from openlibrary.admin import stats

if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(
            f"Usage : {sys.argv[0]} openlibrary_config number_of_days",
            file=sys.stderr,
        )
        sys.exit(-1)
    sys.exit(stats.main(*sys.argv[1:]))
