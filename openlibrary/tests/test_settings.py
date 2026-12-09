import pytest

from infogami import config
from openlibrary import settings
from openlibrary.settings import Settings, copy_settings_to_infogami_config, get_settings, load_settings

DEFAULT_FROM_ADDRESS = Settings.model_fields["from_address"].default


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
