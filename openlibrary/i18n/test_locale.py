from __future__ import annotations

import pytest

from openlibrary.i18n.locale import SUPPORTED_UI_LOCALES, negotiate_ui_locale, parse_accept_language, parse_preferred_lang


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


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("el-GR,el;q=0.9,en;q=0.8", "el"),
        ("he-IL,he;q=0.9,en-US;q=0.8,en;q=0.7", "he"),
        ("fi-FI,fi;q=0.9,en;q=0.8", "fi"),
        ("pt-BR,pt;q=0.9,es-419;q=0.8,en;q=0.7", "pt"),
        ("eo, fr;q=0.9, en;q=0.8", "eo"),
        ("fil-PH, en;q=0.8", "tl"),
        ("fr;q=0.5, es;q=0.9", "es"),
        ("fr;q=0, en;q=0.8", "en"),
        ("PT-br", "pt"),
        ("*", None),
        ("", None),
    ],
)
def test_parse_preferred_lang(header: str, expected: str | None) -> None:
    assert parse_preferred_lang(header) == expected


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("pt-BR,pt;q=0.9,es-419;q=0.8,en;q=0.7", "pt"),
        ("pt-BR, en;q=0.8", "pt"),
        ("eo, fr;q=0.9, en;q=0.8", "fr"),
        ("es-419, en;q=0.5", "es"),
        ("zh-Hant-TW, en;q=0.5", "zh"),
        ("zh-CN, en;q=0.5", "zh"),
        ("da-DK, en;q=0.5", "da"),
        ("fil, en;q=0.8", "tl"),
        ("fil-PH, en;q=0.8", "tl"),
        ("FIL-ph, en;q=0.8", "tl"),
        ("fr;q=0.5, es;q=0.9", "es"),
        ("fr;q=0, es;q=0.5", "es"),
        ("el-GR,el;q=0.9,en;q=0.8", "en"),
        ("el, fr;q=0.9", "fr"),
        ("el", "en"),
        ("PT-br", "pt"),
        ("xx-YY", "en"),
        ("*", "en"),
        ("", "en"),
    ],
)
def test_negotiate_ui_locale(header: str, expected: str) -> None:
    assert negotiate_ui_locale(header) == expected
    assert "en" in SUPPORTED_UI_LOCALES
