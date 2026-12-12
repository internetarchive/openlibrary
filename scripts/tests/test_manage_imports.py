import importlib
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

manage_imports = importlib.import_module("scripts.manage-imports")


def test_import_bot_identifies_itself(monkeypatch):
    monkeypatch.setattr(manage_imports, "_session_cookie", "session=abc")
    manage_imports.get_ol.cache_clear()
    try:
        ol = manage_imports.get_ol("https://openlibrary.org")
    finally:
        manage_imports.get_ol.cache_clear()
    assert ol.user_agent.startswith("OpenLibraryImportBot ")


class FakePool:
    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starmap(self, func, iterable):
        return [func(*args) for args in iterable]


def test_import_all_until_empty_counts_statuses_and_returns(monkeypatch, capsys):
    batches = [["a", "b", "c"], None]
    monkeypatch.setattr(manage_imports.ImportItem, "find_pending", staticmethod(lambda: batches.pop(0)))
    monkeypatch.setattr(manage_imports, "do_import", lambda item, *args: {"a": "created", "b": "failed", "c": "created"}[item])
    monkeypatch.setattr(manage_imports, "get_ol", lambda servername: SimpleNamespace(cookie="session=abc"))
    monkeypatch.setattr(manage_imports.multiprocessing, "Pool", FakePool)
    monkeypatch.setattr(manage_imports.time, "sleep", lambda secs: pytest.fail("--until-empty must not sleep"))

    manage_imports.import_all([], servername="https://openlibrary.org", until_empty=True)

    summary = capsys.readouterr().out
    assert "job_summary job=importbot" in summary
    assert "items_created=2" in summary
    assert "items_failed=1" in summary


def test_import_bot_logs_in_from_settings(monkeypatch):
    logins = []
    monkeypatch.setattr(manage_imports, "_session_cookie", None)
    monkeypatch.setattr(manage_imports, "get_ol_env", lambda: SimpleNamespace(LOCAL_DEV=False))
    settings = SimpleNamespace(importbot_username=SecretStr("bot@example.com"), importbot_password=SecretStr("pw"))
    monkeypatch.setattr(manage_imports, "get_settings", lambda: settings)

    def login(self, username, password):
        logins.append((username, password))
        self.cookie = "session=abc"

    monkeypatch.setattr(manage_imports.OpenLibrary, "login", login)
    monkeypatch.setattr(manage_imports.OpenLibrary, "autologin", lambda self: pytest.fail("must not read the rc file"))
    manage_imports.get_ol.cache_clear()
    try:
        manage_imports.get_ol("https://openlibrary.org")
    finally:
        manage_imports.get_ol.cache_clear()
    assert logins == [("bot@example.com", "pw")]


def test_import_all_until_empty_stops_after_max_seconds(monkeypatch, capsys):
    monkeypatch.setenv("OL_IMPORT_ALL_MAX_SECONDS", "10")
    clock = iter([0, 5, 20])
    monkeypatch.setattr(manage_imports.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(manage_imports.ImportItem, "find_pending", staticmethod(lambda: ["a"]))
    monkeypatch.setattr(manage_imports, "do_import", lambda item, *args: "created")
    monkeypatch.setattr(manage_imports, "get_ol", lambda servername: SimpleNamespace(cookie="session=abc"))
    monkeypatch.setattr(manage_imports.multiprocessing, "Pool", FakePool)

    manage_imports.import_all([], servername="https://openlibrary.org", until_empty=True)

    summary = capsys.readouterr().out
    assert "items_created=1" in summary
    assert "stopped=max_seconds" in summary
