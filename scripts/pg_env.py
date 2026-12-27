#!/usr/bin/env python
"""Print `export PG*=...` lines for the database configured in OL_CONFIG.

libpq clients (psql, pg_dump) read these, so shell scripts can connect with
the same credentials as infobase. Variables already set in the environment
are left alone so they can still be overridden.

Usage: eval "$(python scripts/pg_env.py)"
"""

import os
import shlex
from collections.abc import Mapping
from contextlib import redirect_stdout

import _init_path  # noqa: F401 Imported for its side effect of setting PYTHONPATH
import web

from openlibrary.config import load_config

# web.py db_parameters key -> libpq environment variable
PG_ENV_VARS = {
    "host": "PGHOST",
    "port": "PGPORT",
    "db": "PGDATABASE",
    "user": "PGUSER",
    "pw": "PGPASSWORD",
}


def pg_env_exports(db_parameters: dict, environ: Mapping[str, str]) -> list[str]:
    return [f"export {var}={shlex.quote(str(value))}" for key, var in PG_ENV_VARS.items() if (value := db_parameters.get(key)) and var not in environ]


def main(config_file: str) -> None:
    # infobase prints while loading; keep stdout clean for `eval`
    with open(os.devnull, "w") as devnull, redirect_stdout(devnull):
        load_config(config_file)
    db_parameters = web.config.get("db_parameters") or {}
    for line in pg_env_exports(db_parameters, os.environ):
        print(line)


if __name__ == "__main__":
    main(os.getenv("OL_CONFIG", "conf/openlibrary.yml"))
