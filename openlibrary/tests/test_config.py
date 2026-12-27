import pytest
import web

from infogami import config
from openlibrary.config import PLUGIN_MODULES, SITE_NAME, load_config, load_infogami_config
from openlibrary.settings import Settings


@pytest.fixture
def infobase_configs(monkeypatch):
    """Run load_config without infogami's YAML loader, returning what it passes to Infobase."""
    monkeypatch.setattr("openlibrary.config.infogami.load_config", lambda config_file: None)
    infobase_configs = []
    monkeypatch.setattr("openlibrary.config.server.update_config", infobase_configs.append)
    monkeypatch.setattr(config, "site", "infogami.org")
    monkeypatch.setattr(config, "plugin_modules", [])
    monkeypatch.setattr(config, "login_cookie_name", "infogami_session", raising=False)
    for name in {field.split("__")[0] for field in Settings.model_fields}:
        monkeypatch.setattr(config, name, None, raising=False)
    monkeypatch.setattr(config, "infobase", {}, raising=False)
    monkeypatch.setitem(web.config, "smtp_server", web.config.get("smtp_server"))
    monkeypatch.setitem(web.config, "debug", web.config.get("debug"))
    monkeypatch.setattr("openlibrary.settings._settings", None)
    return infobase_configs


def test_load_config_sets_infogami_constants(monkeypatch, infobase_configs):
    monkeypatch.setattr("openlibrary.config.setup_infobase_config", lambda config_file: None)

    load_config("conf/openlibrary.yml")

    assert config.login_cookie_name == "session"
    assert config.site == SITE_NAME
    assert config.plugin_modules == PLUGIN_MODULES


def test_env_vars_beat_infobase_yml(monkeypatch, infobase_configs):
    monkeypatch.setattr(config, "infobase_config_file", "infobase.yml", raising=False)
    monkeypatch.setenv("INFOBASE_SECRET_KEY", "key-from-env")
    monkeypatch.setenv("OL_DB_PASSWORD", "password-from-env")

    load_config("conf/openlibrary.yml")

    [infobase] = infobase_configs
    assert infobase["secret_key"] == "key-from-env"
    assert infobase["db_parameters"]["password"] == "password-from-env"
    assert infobase["db_parameters"]["database"] == "openlibrary"


def test_infobase_section_used_without_an_infobase_file(monkeypatch, infobase_configs):
    monkeypatch.setattr(config, "infobase_config_file", None, raising=False)
    monkeypatch.setattr(config, "infobase", {"db_parameters": {"database": "from-section"}}, raising=False)
    monkeypatch.setenv("INFOBASE_SECRET_KEY", "key-from-env")

    load_config("conf/openlibrary.yml")

    [infobase] = infobase_configs
    assert infobase["db_parameters"]["database"] == "from-section"
    assert infobase["secret_key"] == "key-from-env"


def test_config_file_is_read_by_infogami(monkeypatch, infobase_configs):
    read = []
    monkeypatch.setattr("openlibrary.config.infogami.load_config", read.append)

    load_config("conf/openlibrary.yml")

    assert read == ["conf/openlibrary.yml"]


def test_no_config_file_loads_env_vars_and_defaults(monkeypatch, infobase_configs):
    def fail(config_file):
        raise AssertionError(f"read {config_file}")

    monkeypatch.setattr("openlibrary.config.infogami.load_config", fail)
    monkeypatch.setattr(config, "db_parameters", None)
    monkeypatch.setenv("OL_SERVERNAME", "env.example.org")
    monkeypatch.setenv("OL_DB_HOST", "db.example.org")
    monkeypatch.setenv("INFOBASE_SECRET_KEY", "key-from-env")

    load_config(None)

    assert config.site == SITE_NAME
    assert config.plugin_modules == PLUGIN_MODULES
    assert config.servername == "env.example.org"
    assert web.config.db_parameters is None
    [infobase] = infobase_configs
    assert infobase["db_parameters"] == {"host": "db.example.org"}
    assert infobase["secret_key"] == "key-from-env"
    assert infobase["account_bot"] == Settings.model_fields["infobase__account_bot"].default


def test_smtp_port_reaches_web_config_for_the_web_server(monkeypatch, infobase_configs):
    """The web server loads its config with load_infogami_config(), not load_config()."""
    monkeypatch.setattr("openlibrary.config.setup_infobase_config", lambda config_file: None)
    monkeypatch.setattr(config, "smtp_port", 1025, raising=False)
    monkeypatch.setitem(web.config, "smtp_port", None)

    load_infogami_config("conf/openlibrary.yml")

    assert web.config.smtp_port == 1025
