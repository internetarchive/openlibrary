import importlib

manage_imports = importlib.import_module("scripts.manage-imports")


def test_import_bot_identifies_itself(monkeypatch):
    monkeypatch.setattr(manage_imports, "_session_cookie", "session=abc")
    manage_imports.get_ol.cache_clear()
    try:
        ol = manage_imports.get_ol("https://openlibrary.org")
    finally:
        manage_imports.get_ol.cache_clear()
    assert ol.user_agent.startswith("OpenLibraryImportBot ")
