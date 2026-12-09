import copy

import pytest

from openlibrary.coverstore import config, oldb
from openlibrary.coverstore.server import load_config
from openlibrary.coverstore.settings import EMPTY_GIF, CoverstoreSettings

YAML = """\
db_parameters:
    dbn: postgres
    db: coverstore
    host: db
ol_db_parameters:
    dbn: postgres
    db: openlibrary
    host: ol-db
    port: 6432
    user: from-yaml
    password: from-yaml
data_root: /var/lib/coverstore
default_image: static/images/empty.gif
sentry:
    enabled: true
    dsn: from-yaml
    environment: production
"""


@pytest.fixture(autouse=True)
def restore_coverstore_config():
    """Undo what load_config writes into the config module, including keys it adds."""
    before = {k: copy.deepcopy(v) for k, v in vars(config).items() if not k.startswith("__")}
    yield
    for name in [k for k in vars(config) if not k.startswith("__") and k not in before]:
        delattr(config, name)
    for name, value in before.items():
        setattr(config, name, value)


@pytest.fixture(autouse=True)
def no_settings_env_vars(monkeypatch):
    for field in CoverstoreSettings.model_fields.values():
        if isinstance(field.validation_alias, str):
            monkeypatch.delenv(field.validation_alias, raising=False)


@pytest.fixture
def config_file(tmp_path):
    def write(text: str) -> str:
        path = tmp_path / "coverstore.yml"
        path.write_text(text)
        return str(path)

    return write


def test_yaml_alone_loads_as_before(config_file):
    load_config(config_file(YAML))

    assert config.db_parameters == {"dbn": "postgres", "db": "coverstore", "host": "db"}
    assert config.ol_db_parameters["password"] == "from-yaml"
    assert config.data_root == "/var/lib/coverstore"
    assert config.default_image == "static/images/empty.gif"
    assert config.sentry == {"enabled": True, "dsn": "from-yaml", "environment": "production"}
    assert not hasattr(config, "http_proxy")


def test_defaults_fill_gaps(config_file):
    load_config(config_file("data_root: /var/lib/coverstore\ndb_parameters: {host: db}\n"))

    assert config.default_image == EMPTY_GIF
    assert config.db_parameters == {"host": "db", "dbn": "postgres", "db": "coverstore"}


def test_ol_database_and_memcache_stay_unconfigured(config_file):
    load_config(config_file("data_root: /var/lib/coverstore\n"))

    assert not hasattr(config, "ol_db_parameters")
    assert not hasattr(config, "ol_memcache_servers")
    assert not oldb.is_supported()


def test_env_vars_beat_yaml(monkeypatch, config_file):
    monkeypatch.setenv("COVERSTORE_DB_HOST", "covers-db.example.org")
    monkeypatch.setenv("COVERSTORE_DB_PASSWORD", "covers-secret")
    monkeypatch.setenv("OL_DB_PASSWORD", "ol-secret")
    monkeypatch.setenv("COVERSTORE_DATA_ROOT", "/1/covers")
    monkeypatch.setenv("COVERSTORE_SENTRY_DSN", "from-env")
    monkeypatch.setenv("COVERSTORE_SENTRY__TRACES_SAMPLE_RATE", "0.02")

    load_config(config_file(YAML))

    assert config.db_parameters == {"dbn": "postgres", "db": "coverstore", "host": "covers-db.example.org", "password": "covers-secret"}
    assert config.ol_db_parameters["password"] == "ol-secret"
    assert config.ol_db_parameters["user"] == "from-yaml"
    assert config.data_root == "/1/covers"
    assert config.sentry == {"enabled": True, "dsn": "from-env", "environment": "production", "traces_sample_rate": 0.02}


def test_main_apps_sentry_dsn_is_not_coverstores(monkeypatch, config_file):
    monkeypatch.setenv("SENTRY_DSN", "main-app")

    load_config(config_file(YAML))

    assert config.sentry["dsn"] == "from-yaml"


def test_lists_and_proxy_from_env_vars(monkeypatch, config_file):
    monkeypatch.setenv("OL_HTTP_PROXY", "http://user:pass@proxy:3128")
    monkeypatch.setenv("OL_MEMCACHE_SERVERS", '["mem0:11211", "mem1:11211"]')
    monkeypatch.setenv("COVERSTORE_NO_PROXY_ADDRESSES", '["localhost", ".archive.org"]')
    monkeypatch.setenv("COVERSTORE_BLOCKED_COVERS", "[5731973]")

    load_config(config_file(YAML))

    assert config.get("http_proxy") == "http://user:pass@proxy:3128"
    assert config.ol_memcache_servers == ["mem0:11211", "mem1:11211"]
    assert config.no_proxy_addresses == ["localhost", ".archive.org"]
    assert config.blocked_covers == [5731973]


def test_secrets_are_not_read_from_yaml(config_file):
    load_config(config_file("sentry__dsn: from-yaml\ndb_parameters__password: from-yaml\n"))

    assert "dsn" not in config.get("sentry", {})
    assert "password" not in config.db_parameters
