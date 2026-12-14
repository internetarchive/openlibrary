import copy

import pytest
import web

from infogami import config
from openlibrary import settings
from openlibrary.settings import Settings, copy_settings_to_infogami_config, get_settings, load_settings

DEFAULT_FROM_ADDRESS = Settings.model_fields["from_address"].default


@pytest.fixture(autouse=True)
def restore_config(monkeypatch):
    """Undo what copy_settings_to_infogami_config writes into the module-level config, defaults included."""
    for name in {field.split("__")[0] for field in Settings.model_fields}:
        current = getattr(config, name, None)
        monkeypatch.setattr(config, name, copy.deepcopy(current), raising=False)
    monkeypatch.setitem(web.config, "smtp_server", web.config.get("smtp_server"))
    monkeypatch.setitem(web.config, "debug", web.config.get("debug"))


@pytest.fixture(autouse=True)
def unloaded_settings(monkeypatch):
    monkeypatch.setattr(settings, "_settings", None)
    monkeypatch.delenv("OL_FROM_ADDRESS", raising=False)


@pytest.fixture
def config_file(tmp_path):
    def write(text: str) -> str:
        path = tmp_path / "openlibrary.yml"
        path.write_text(text)
        return str(path)

    return write


def test_default_when_yaml_lacks_the_key(config_file):
    assert load_settings(config_file("site: openlibrary.org\n")).from_address == DEFAULT_FROM_ADDRESS


def test_yaml_value_beats_default(config_file):
    assert load_settings(config_file('from_address: "Test <test@example.org>"\n')).from_address == "Test <test@example.org>"


def test_env_var_beats_yaml(monkeypatch, config_file):
    monkeypatch.setenv("OL_FROM_ADDRESS", "Env <env@example.org>")
    assert load_settings(config_file('from_address: "Test <test@example.org>"\n')).from_address == "Env <env@example.org>"


def test_empty_env_var_is_ignored(monkeypatch, config_file):
    monkeypatch.setenv("OL_FROM_ADDRESS", "")
    assert load_settings(config_file('from_address: "Test <test@example.org>"\n')).from_address == "Test <test@example.org>"


def test_no_config_file_reads_env_vars_and_defaults(monkeypatch):
    monkeypatch.setenv("OL_SERVERNAME", "env.example.org")
    loaded = load_settings(None)
    assert loaded.servername == "env.example.org"
    assert loaded.from_address == DEFAULT_FROM_ADDRESS


@pytest.mark.parametrize(("value", "expected"), [(None, True), ("", True), ("true", True), ("false", False)])
def test_in_process_writes_on_unless_false(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("OL_IN_PROCESS_WRITES", raising=False)
    else:
        monkeypatch.setenv("OL_IN_PROCESS_WRITES", value)

    assert load_settings(None).in_process_writes is expected


def test_get_settings_returns_loaded_settings(config_file):
    loaded = load_settings(config_file("{}\n"))
    assert get_settings() is loaded


def test_get_settings_before_loading_raises():
    with pytest.raises(RuntimeError, match="load_settings"):
        get_settings()


def test_copy_settings_to_infogami_config(monkeypatch):
    monkeypatch.setattr(config, "from_address", "noreply@infogami.org", raising=False)

    copy_settings_to_infogami_config(Settings(from_address="Test <test@example.org>"))

    assert config.from_address == "Test <test@example.org>"


@pytest.mark.parametrize(("debug", "expected"), [(False, False), (True, True), (None, True)])
def test_debug_setting_sets_web_config_debug(monkeypatch, debug, expected):
    monkeypatch.setitem(web.config, "debug", True)

    copy_settings_to_infogami_config(Settings(debug=debug))

    assert web.config.debug is expected


@pytest.fixture
def copy_env_to_config(monkeypatch):
    """Copy Settings read from the env onto infogami config, leaving from_address as it was."""
    monkeypatch.setattr(config, "from_address", config.from_address)
    return lambda: copy_settings_to_infogami_config(Settings())


def test_env_var_replaces_nested_yaml_value(monkeypatch, copy_env_to_config):
    monkeypatch.setattr(config, "sentry", web.storage(enabled=True, dsn="from-yaml"), raising=False)
    monkeypatch.setenv("SENTRY_DSN", "from-env")

    copy_env_to_config()

    assert config.sentry.dsn == "from-env"
    assert config.sentry.enabled is True


@pytest.mark.parametrize("env_value", [None, ""])
def test_yaml_value_kept_when_env_var_unset_or_empty(monkeypatch, copy_env_to_config, env_value):
    monkeypatch.setattr(config, "sentry", web.storage(dsn="from-yaml"), raising=False)
    if env_value is None:
        monkeypatch.delenv("SENTRY_DSN", raising=False)
    else:
        monkeypatch.setenv("SENTRY_DSN", env_value)

    copy_env_to_config()

    assert config.sentry.dsn == "from-yaml"


@pytest.mark.parametrize("features", [None, web.storage(debug="enabled", other=1)])
def test_missing_or_non_mapping_parents_are_replaced(monkeypatch, copy_env_to_config, features):
    monkeypatch.setattr(config, "features", features, raising=False)
    monkeypatch.setenv("DEBUG_FEATURE_TOKEN", "x")

    copy_env_to_config()

    assert config.features.debug.value == "x"
    if features:
        assert config.features.other == 1


def test_top_level_key(monkeypatch, copy_env_to_config):
    monkeypatch.setattr(config, "otp_seed", "from-yaml", raising=False)
    monkeypatch.setenv("OTP_SEED", "from-env")

    copy_env_to_config()

    assert config.otp_seed == "from-env"


def test_json_env_var_replaces_mapping(monkeypatch, copy_env_to_config):
    monkeypatch.setattr(config, "lenny_nodes", web.storage(old=web.storage(issuer="from-yaml")), raising=False)
    monkeypatch.setenv("LENNY_NODES_JSON", '{"lenny": {"issuer": "https://example.org", "client_secret": "s3cret"}}')
    assert "s3cret" not in repr(Settings())

    copy_env_to_config()

    assert set(config.lenny_nodes) == {"lenny"}
    assert config.lenny_nodes["lenny"] == {"issuer": "https://example.org", "client_secret": "s3cret"}


def test_invalid_json_names_the_variable_not_the_value(monkeypatch):
    monkeypatch.setenv("LENNY_NODES_JSON", "{not json hunter2")

    with pytest.raises(ValueError, match="LENNY_NODES_JSON") as excinfo:
        Settings()

    assert "hunter2" not in str(excinfo.value)


def test_secrets_are_not_read_from_yaml(config_file):
    loaded = load_settings(config_file("sentry__dsn: from-yaml\nlenny_nodes: {lenny: {issuer: https://example.org}}\n"))
    assert loaded.sentry__dsn is None
    assert loaded.lenny_nodes is None


def test_nested_default_fills_a_gap(monkeypatch, copy_env_to_config):
    monkeypatch.setattr(config, "plugin_worksearch", web.storage(solr_base_url="http://solr"), raising=False)
    monkeypatch.setattr(config, "infobase", {}, raising=False)

    copy_env_to_config()

    assert config.plugin_worksearch == {"solr_base_url": "http://solr", "spellcheck_count": 3}
    assert config.infobase == {
        "account_bot": "/people/AccountBot",
        "user_root": "/people/",
        "verify_user_email": True,
        "plugins": ["openlibrary.olbase"],
        "cache": {"type": "memcache"},
        "use_transaction_details_table": True,
    }


def test_nested_yaml_value_beats_default(monkeypatch, copy_env_to_config):
    monkeypatch.setattr(config, "plugin_worksearch", web.storage(spellcheck_count=5), raising=False)

    copy_env_to_config()

    assert config.plugin_worksearch.spellcheck_count == 5


def test_env_var_beats_nested_yaml_value(monkeypatch, copy_env_to_config):
    monkeypatch.setattr(config, "plugin_worksearch", web.storage(spellcheck_count=5), raising=False)
    monkeypatch.setenv("OL_PLUGIN_WORKSEARCH__SPELLCHECK_COUNT", "7")

    copy_env_to_config()

    assert config.plugin_worksearch.spellcheck_count == 7


def test_default_leaves_a_non_mapping_parent(monkeypatch, copy_env_to_config):
    monkeypatch.setattr(config, "admin", "not a mapping", raising=False)

    copy_env_to_config()

    assert config.admin == "not a mapping"


def test_db_parameters_stay_unset_without_a_database(copy_env_to_config, monkeypatch):
    # The affiliate server and the async DB pool treat a missing db_parameters as "no database configured".
    monkeypatch.setattr(config, "infobase", {}, raising=False)

    copy_env_to_config()

    assert "db_parameters" not in config.infobase


def test_per_environment_env_vars(monkeypatch, copy_env_to_config):
    monkeypatch.setattr(config, "infobase", {"db_parameters": {"host": "from-yaml", "username": "ol"}}, raising=False)
    monkeypatch.setenv("OL_MEMCACHE_SERVERS", '["mem0:11211", "mem1:11211"]')
    monkeypatch.setenv("OL_DB_HOST", "db.example.org")
    monkeypatch.setenv("OL_DB_PORT", "6432")
    monkeypatch.setenv("OL_PLUGIN_WORKSEARCH__SOLR_BASE_URL", "http://solr:8983/solr/openlibrary")

    copy_env_to_config()

    assert config.memcache_servers == ["mem0:11211", "mem1:11211"]
    assert config.infobase["db_parameters"] == {"host": "db.example.org", "port": 6432, "username": "ol"}
    assert config.plugin_worksearch.solr_base_url == "http://solr:8983/solr/openlibrary"


def test_smtp_server_env_var_reaches_web_config(monkeypatch, copy_env_to_config):
    monkeypatch.setitem(web.config, "smtp_server", "from-yaml")
    monkeypatch.setenv("OL_SMTP_SERVER", "mail.example.org")

    copy_env_to_config()

    assert config.smtp_server == web.config.smtp_server == "mail.example.org"


def test_debug_feature_defined_only_with_a_token(monkeypatch, copy_env_to_config):
    monkeypatch.setattr(config, "features", None, raising=False)
    monkeypatch.delenv("DEBUG_FEATURE_TOKEN", raising=False)

    copy_env_to_config()
    assert config.features is None

    monkeypatch.setenv("DEBUG_FEATURE_TOKEN", "tok")
    copy_env_to_config()
    assert config.features.debug == {"value": "tok", "filter": "queryparam", "name": "debug"}


def test_debug_feature_keeps_yaml_filter(monkeypatch, copy_env_to_config):
    monkeypatch.setattr(config, "features", web.storage(debug=web.storage(filter="usergroup", usergroup="/usergroup/admin")), raising=False)
    monkeypatch.setenv("DEBUG_FEATURE_TOKEN", "tok")

    copy_env_to_config()

    assert config.features.debug.filter == "usergroup"


def test_infobase_flags_and_pool_size_from_env(monkeypatch, copy_env_to_config):
    monkeypatch.setattr(config, "infobase", {"db_parameters": {"host": "db"}}, raising=False)
    monkeypatch.setenv("OL_DB_MAXCACHED", "15")
    monkeypatch.setenv("OL_INFOBASE__USE_BOT_COLUMN", "false")
    monkeypatch.setenv("OL_INFOBASE__USE_MACHINE_COMMENT", "true")

    copy_env_to_config()

    assert config.infobase["db_parameters"] == {"host": "db", "maxcached": 15}
    assert config.infobase["use_bot_column"] is False
    assert config.infobase["use_machine_comment"] is True
