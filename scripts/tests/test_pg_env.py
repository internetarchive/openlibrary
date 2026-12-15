import subprocess
import sys
from unittest.mock import MagicMock

# pg_env imports _init_path (for its side effect), which only works from the scripts directory.
sys.modules["_init_path"] = MagicMock()

from scripts.pg_env import pg_env_exports

PROD_LIKE = {
    "dbn": "postgres",
    "db": "openlibrary",
    "user": "openlibrary",
    "pw": "s3cr3t",
    "host": "ol-db0",
    "port": 6432,
}


def test_maps_all_db_parameters():
    assert pg_env_exports(PROD_LIKE, {}) == [
        "export PGHOST=ol-db0",
        "export PGPORT=6432",
        "export PGDATABASE=openlibrary",
        "export PGUSER=openlibrary",
        "export PGPASSWORD=s3cr3t",
    ]


def test_skips_missing_and_empty_values():
    # infobase defaults pw to "" when no password is configured
    params = {"dbn": "postgres", "db": "openlibrary", "user": "ol", "pw": ""}
    assert pg_env_exports(params, {}) == [
        "export PGDATABASE=openlibrary",
        "export PGUSER=ol",
    ]


def test_existing_env_vars_win():
    exports = pg_env_exports(PROD_LIKE, {"PGHOST": "other", "PGPASSWORD": "x"})
    assert not any(e.startswith(("export PGHOST=", "export PGPASSWORD=")) for e in exports)
    assert "export PGPORT=6432" in exports


def test_quoting_survives_eval():
    tricky = "p@ss 'w\"ord' $HOME `id`;"
    exports = pg_env_exports({"pw": tricky}, {})
    result = subprocess.run(
        ["bash", "-c", f'{exports[0]}\nprintf %s "$PGPASSWORD"'],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout == tricky


def test_dev_config_end_to_end():
    # Run as a subprocess: load_config mutates global config, and under pytest it
    # only allows conf/openlibrary.yml anyway.
    result = subprocess.run(
        [sys.executable, "scripts/pg_env.py"],
        env={"PATH": "/usr/bin:/bin", "OL_CONFIG": "conf/openlibrary.yml"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.splitlines() == [
        "export PGHOST=db",
        "export PGDATABASE=openlibrary",
    ]
