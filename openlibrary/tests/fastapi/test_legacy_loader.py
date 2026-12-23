from __future__ import annotations

import pytest
import web

from infogami import config
from openlibrary.asgi_app import _load_legacy_wsgi, _setup_legacy_plugins


@pytest.fixture
def loaded_config_files(monkeypatch: pytest.MonkeyPatch):
    """Run _load_legacy_wsgi without loading any config or setting up the plugins, returning the config files it loads."""
    loaded = []
    monkeypatch.setattr("openlibrary.config.load_infogami_config", loaded.append)
    monkeypatch.setattr("openlibrary.asgi_app._setup_legacy_plugins", lambda: None)
    monkeypatch.setattr(config, "plugin_path", list(config.plugin_path))
    monkeypatch.setattr(config, "middleware", list(config.middleware))
    return loaded


def test_loads_the_ol_config_file(monkeypatch: pytest.MonkeyPatch, loaded_config_files):
    monkeypatch.setenv("OL_CONFIG", "/olsystem/etc/openlibrary.yml")
    _load_legacy_wsgi()
    assert loaded_config_files == ["/olsystem/etc/openlibrary.yml"]


@pytest.mark.parametrize("ol_config", [None, ""])
def test_no_config_file_without_ol_config(monkeypatch: pytest.MonkeyPatch, loaded_config_files, ol_config: str | None):
    if ol_config is None:
        monkeypatch.delenv("OL_CONFIG", raising=False)
    else:
        monkeypatch.setenv("OL_CONFIG", ol_config)
    _load_legacy_wsgi()
    assert loaded_config_files == [None]


def test_setup_legacy_plugins_sets_up_infobase(monkeypatch: pytest.MonkeyPatch):
    """Without this, saves made through FastAPI wouldn't clear caches until something else connected to Infobase."""
    calls = []
    monkeypatch.setattr("openlibrary.plugins.openlibrary.connection._update_infobase_config", lambda: calls.append("infobase"))
    monkeypatch.setattr(config, "db_printing", False, raising=False)
    monkeypatch.setattr(web.config, "db_printing", True, raising=False)
    _setup_legacy_plugins()
    assert calls == ["infobase"]
    assert web.config.db_printing is False
