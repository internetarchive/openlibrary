import pytest
import web

from infogami import config
from openlibrary.config import apply_env_overrides, load_config


@pytest.fixture
def overrides(monkeypatch):
    def set_overrides(mapping: dict[str, str], json_mapping: dict[str, str] | None = None):
        monkeypatch.setattr("openlibrary.config.ENV_OVERRIDES", mapping)
        monkeypatch.setattr("openlibrary.config.JSON_ENV_OVERRIDES", json_mapping or {})

    return set_overrides


def test_env_var_replaces_nested_yaml_value(monkeypatch, overrides):
    overrides({"SENTRY_DSN": "sentry.dsn"})
    monkeypatch.setattr(config, "sentry", web.storage(enabled=True, dsn="from-yaml"), raising=False)
    monkeypatch.setenv("SENTRY_DSN", "from-env")

    apply_env_overrides()

    assert config.sentry.dsn == "from-env"
    assert config.sentry.enabled is True


def test_yaml_value_kept_when_env_var_unset_or_empty(monkeypatch, overrides):
    overrides({"SENTRY_DSN": "sentry.dsn"})
    monkeypatch.setattr(config, "sentry", web.storage(dsn="from-yaml"), raising=False)

    monkeypatch.delenv("SENTRY_DSN", raising=False)
    apply_env_overrides()
    assert config.sentry.dsn == "from-yaml"

    monkeypatch.setenv("SENTRY_DSN", "")
    apply_env_overrides()
    assert config.sentry.dsn == "from-yaml"


def test_missing_parents_are_created(monkeypatch, overrides):
    overrides({"OL_TEST_DEEP": "ol_test_section.inner.value"})
    monkeypatch.setattr(config, "ol_test_section", None, raising=False)
    monkeypatch.setenv("OL_TEST_DEEP", "x")

    apply_env_overrides()

    assert config.ol_test_section.inner.value == "x"


def test_null_intermediate_section_is_replaced(monkeypatch, overrides):
    overrides({"OL_TEST_DEEP": "ol_test_section.inner.value"})
    monkeypatch.setattr(config, "ol_test_section", web.storage(inner=None, other=1), raising=False)
    monkeypatch.setenv("OL_TEST_DEEP", "x")

    apply_env_overrides()

    assert config.ol_test_section.inner.value == "x"
    assert config.ol_test_section.other == 1


def test_top_level_key(monkeypatch, overrides):
    overrides({"OL_TEST_TOP": "ol_test_top"})
    monkeypatch.setattr(config, "ol_test_top", "from-yaml", raising=False)
    monkeypatch.setenv("OL_TEST_TOP", "from-env")

    apply_env_overrides()

    assert config.get("ol_test_top") == "from-env"


def test_json_env_var_replaces_mapping_as_storage(monkeypatch, overrides):
    overrides({}, {"OL_TEST_JSON": "ol_test_nodes"})
    monkeypatch.setattr(config, "ol_test_nodes", web.storage(old=web.storage(issuer="from-yaml")), raising=False)
    monkeypatch.setenv("OL_TEST_JSON", '{"lenny": {"issuer": "https://example.org", "client_id": "id"}}')

    apply_env_overrides()

    assert set(config.ol_test_nodes) == {"lenny"}
    assert config.ol_test_nodes.lenny.issuer == "https://example.org"
    assert config.ol_test_nodes["lenny"]["client_id"] == "id"


def test_invalid_json_names_the_variable_not_the_value(monkeypatch, overrides):
    overrides({}, {"OL_TEST_JSON": "ol_test_nodes"})
    monkeypatch.setenv("OL_TEST_JSON", "{not json hunter2")

    with pytest.raises(ValueError, match="OL_TEST_JSON") as excinfo:
        apply_env_overrides()

    assert "hunter2" not in str(excinfo.value)
    assert excinfo.value.__cause__ is None


def test_load_config_sets_infogami_login_cookie_name(monkeypatch):
    monkeypatch.setattr("openlibrary.config.infogami.load_config", lambda config_file: None)
    monkeypatch.setattr("openlibrary.config.setup_infobase_config", lambda config_file: None)
    monkeypatch.setattr("openlibrary.config.server.update_config", lambda infobase: None)
    monkeypatch.setattr(config, "login_cookie_name", "infogami_session", raising=False)
    monkeypatch.setattr(config, "infobase", {}, raising=False)
    monkeypatch.setattr(config, "from_address", None, raising=False)
    monkeypatch.setattr("openlibrary.settings._settings", None)

    load_config("conf/openlibrary.yml")

    assert config.login_cookie_name == "session"
