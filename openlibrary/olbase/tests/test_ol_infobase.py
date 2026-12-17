from unittest.mock import MagicMock

from infogami.infobase import cache
from openlibrary.core.infobase_cache import Client
from openlibrary.core.legacy_docs import fix_table_of_contents
from openlibrary.plugins import ol_infobase
from openlibrary.plugins.ol_infobase import OLIndexer


class TestOLIndexer:
    def test_expand_isbns(self):
        indexer = OLIndexer()
        isbn_10 = ["123456789X"]
        isbn_13 = ["9781234567897"]
        both = isbn_10 + isbn_13
        assert indexer.expand_isbns([]) == []
        assert sorted(indexer.expand_isbns(isbn_10)) == both
        assert sorted(indexer.expand_isbns(isbn_13)) == both
        assert sorted(indexer.expand_isbns(both)) == both


class TestFixTableOfContents:
    def test_legacy_shapes(self):
        assert fix_table_of_contents(["Preface", {"value": "Chapter One"}]) == [
            {"level": 0, "label": "", "title": "Preface", "pagenum": ""},
            {"level": 0, "label": "", "title": "Chapter One", "pagenum": ""},
        ]

    def test_coerces_core_fields(self):
        assert fix_table_of_contents([{"level": "2", "title": "Chapter One"}]) == [{"level": 2, "label": "", "title": "Chapter One", "pagenum": ""}]

    def test_preserves_extra_fields(self):
        toc = [
            {
                "level": 0,
                "title": "Preface",
                "pagenum": "1",
                "authors": [{"name": "Alice Author"}],
                "subtitle": "A beginning",
                "description": "Some description",
                "type": {"key": "/type/toc_item"},
            }
        ]
        assert fix_table_of_contents(toc) == [{"label": "", **toc[0]}]

    def test_drops_empty_rows(self):
        assert fix_table_of_contents(["", {}, {"type": {"key": "/type/toc_item"}}]) == []


def test_init_plugin_registers_listener_on_the_infobase_get_site_creates(monkeypatch):
    infobase = MagicMock()
    monkeypatch.setattr(ol_infobase.server, "_infobase", None, raising=False)

    def get_site(name):
        ol_infobase.server._infobase = infobase

    monkeypatch.setattr(ol_infobase.config, "errorlog", None, raising=False)
    monkeypatch.setattr(ol_infobase.server, "get_site", get_site)
    monkeypatch.setattr(ol_infobase.server.app, "add_mapping", lambda *args: None)
    monkeypatch.setattr(ol_infobase, "setup_logging", lambda: None)

    ol_infobase.init_plugin()

    infobase.add_event_listener.assert_called_once_with(ol_infobase.invalidate_most_recent_change)


def test_legacy_document_cache_config_uses_the_valkey_adapter():
    assert isinstance(cache.create_cache("valkey"), Client)
    assert isinstance(cache.create_cache("memcache", servers=["unused:11211"]), Client)
