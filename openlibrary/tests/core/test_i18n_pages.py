from typing import TYPE_CHECKING

import web

from openlibrary.core import i18n_pages

if TYPE_CHECKING:
    from openlibrary.mocks.mock_infobase import MockSite


def save_pages(mock_site: MockSite, *keys: str) -> None:
    for key in keys:
        mock_site.save({"key": key, "type": {"key": "/type/page"}})


class TestGetTranslations:
    def test_returns_the_language_tags_that_have_a_doc(self, mock_site):
        save_pages(mock_site, "/subjects.es", "/subjects.de", "/subjects.zh")

        assert i18n_pages.get_translations_uncached("/subjects") == ["de", "es", "zh"]

    def test_returns_nothing_when_there_are_no_translations(self, mock_site):
        assert i18n_pages.get_translations_uncached("/subjects") == []

    def test_ignores_a_malformed_tag(self, mock_site):
        # /tour.en.en and /about/catalog.en.en both exist in production.
        save_pages(mock_site, "/tour.en", "/tour.es", "/tour.en.en")

        assert i18n_pages.get_translations_uncached("/tour") == ["en", "es"]

    def test_ignores_a_key_nested_under_a_translation(self, mock_site):
        # "key~" is a LIKE, so "/help.*" also matches keys below "/help.es".
        save_pages(mock_site, "/help.es", "/help.es/faq")

        assert i18n_pages.get_translations_uncached("/help") == ["es"]

    def test_does_not_match_a_page_whose_key_merely_starts_the_same(self, mock_site):
        save_pages(mock_site, "/help.es", "/helpers.es")

        assert i18n_pages.get_translations_uncached("/help") == ["es"]

    def test_accepts_a_region_subtag(self, mock_site):
        save_pages(mock_site, "/about.pt-BR", "/about.en")

        assert i18n_pages.get_translations_uncached("/about") == ["en", "pt-BR"]


class TestI18nAlternateLinks:
    def test_lists_every_translation_and_an_x_default(self, mock_site, monkeypatch):
        monkeypatch.setattr(i18n_pages, "get_translations", lambda key: ["en", "es"])
        web.ctx.home = "https://openlibrary.org"

        assert i18n_pages.i18n_alternate_links("/subjects") == [
            '<link rel="alternate" hreflang="en" href="https://openlibrary.org/subjects?lang=en" />',
            '<link rel="alternate" hreflang="es" href="https://openlibrary.org/subjects?lang=es" />',
            '<link rel="alternate" hreflang="x-default" href="https://openlibrary.org/subjects" />',
        ]

    def test_one_translation_is_not_a_set(self, mock_site, monkeypatch):
        monkeypatch.setattr(i18n_pages, "get_translations", lambda key: ["es"])
        web.ctx.home = "https://openlibrary.org"

        assert i18n_pages.i18n_alternate_links("/subjects") == []

    def test_a_page_with_no_translations_gets_no_links(self, mock_site, monkeypatch):
        monkeypatch.setattr(i18n_pages, "get_translations", lambda key: [])
        web.ctx.home = "https://openlibrary.org"

        assert i18n_pages.i18n_alternate_links("/bookdrive") == []

    def test_the_home_page_is_looked_up_as_index_but_linked_as_root(self, mock_site, monkeypatch):
        looked_up = []

        def fake(key):
            looked_up.append(key)
            return ["en", "es"]

        monkeypatch.setattr(i18n_pages, "get_translations", fake)
        web.ctx.home = "https://openlibrary.org"

        links = i18n_pages.i18n_alternate_links("/")

        assert looked_up == ["/index"]
        assert links[0] == '<link rel="alternate" hreflang="en" href="https://openlibrary.org/?lang=en" />'
