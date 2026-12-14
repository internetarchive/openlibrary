from __future__ import annotations

import pytest

from openlibrary.i18n.locale import SUPPORTED_UI_LOCALES, negotiate_ui_locale, parse_accept_language


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("", []),
        ("   ", []),
        ("pt-BR,pt;q=0.9,es-419;q=0.8,en;q=0.7", ["pt_BR", "pt", "es_419", "en"]),
        ("fr;q=0.5, es;q=0.9", ["es", "fr"]),
        ("en-US, fr-FR", ["en_US", "fr_FR"]),
        ("fr;q=0, en;q=0.8", ["en"]),
        ("fr;q=0.0, es;q=0.000", []),
        ("*, fr;q=0.8", ["fr"]),
        ("*;q=0.5, de;q=0.9", ["de"]),
        ("pt-BR; level=1; Q=0.8, en;q=0.5", ["pt_BR", "en"]),
        ("fr;q=invalid, es;q=0.8", ["es"]),
        ("fr;q=1.5, de;q=-0.1, it;q=nan, ro;q=inf, es;q=0.7", ["es"]),
        (";;;, ../../etc/passwd, invalid---tag, fr", ["fr"]),
    ],
)
def test_parse_accept_language(header: str, expected: list[str]) -> None:
    assert parse_accept_language(header) == expected


def test_negotiate_region_match_and_fallback() -> None:
    header = "pt-BR,pt;q=0.9,es-419;q=0.8,en;q=0.7"
    assert negotiate_ui_locale(header, ["en", "es", "fr", "pt_BR", "pt"]) == "pt_BR"
    assert negotiate_ui_locale(header, ["en", "es", "fr", "pt"]) == "pt"
    assert negotiate_ui_locale(header) == "pt"


def test_negotiate_falls_back_to_later_supported_language_not_english() -> None:
    # When the first preference isn't available, select the next supported preference
    # instead of falling straight back to English.
    assert negotiate_ui_locale("nl, fr", ["en", "fr"]) == "fr"
    assert negotiate_ui_locale("eo, fr;q=0.9, en;q=0.8") == "fr"


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("pt-BR, en;q=0.8", "pt"),
        ("es-419, en;q=0.5", "es"),
        ("zh-Hant-TW, en;q=0.5", "zh"),
        ("zh-CN, en;q=0.5", "zh"),
        ("da-DK, en;q=0.5", "da"),
        ("fr;q=0.5, es;q=0.9", "es"),
        ("fr;q=0, es;q=0.5", "es"),
        ("el, fr;q=0.9", "fr"),
        ("el", "en"),
        ("PT-br", "pt"),
        ("xx-YY", "en"),
        ("*", "en"),
        ("", "en"),
    ],
)
def test_negotiate_ui_locale_defaults(header: str, expected: str) -> None:
    assert negotiate_ui_locale(header) == expected


def test_negotiate_preserves_canonical_casing_from_available() -> None:
    assert negotiate_ui_locale("PT-br", ["en", "pt_BR"]) == "pt_BR"
    assert negotiate_ui_locale("pt-br", ["en", "pt_BR"]) == "pt_BR"
    assert negotiate_ui_locale("PT-br", ["en", "pt"]) == "pt"


def test_negotiate_with_empty_available_locales() -> None:
    assert negotiate_ui_locale("fr, en", []) == "en"
    assert "en" in SUPPORTED_UI_LOCALES
