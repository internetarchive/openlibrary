from infogami import config
from openlibrary.config import load_config


def test_load_config_sets_infogami_login_cookie_name(monkeypatch):
    monkeypatch.setattr("openlibrary.config.infogami.load_config", lambda config_file: None)
    monkeypatch.setattr("openlibrary.config.setup_infobase_config", lambda config_file: None)
    monkeypatch.setattr("openlibrary.config.server.update_config", lambda infobase: None)
    monkeypatch.setattr(config, "login_cookie_name", "infogami_session", raising=False)
    monkeypatch.setattr(config, "infobase", {}, raising=False)
    monkeypatch.setattr(config, "from_address", None, raising=False)
    monkeypatch.setattr(config, "http_request_timeout", None, raising=False)
    monkeypatch.setattr("openlibrary.settings._settings", None)

    load_config("conf/openlibrary.yml")

    assert config.login_cookie_name == "session"
