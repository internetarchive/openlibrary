from __future__ import annotations

import re

from babel.core import negotiate_locale

# Kept in sync with get_supported_languages() in openlibrary/plugins/openlibrary/code.py
# (enforced by openlibrary/i18n/test_language_menu.py). Defined as plain codes here so
# Accept-Language negotiation can run before request context setup without calling _().
SUPPORTED_UI_LOCALES: tuple[str, ...] = (
    "az",
    "id",
    "ca",
    "cs",
    "da",
    "de",
    "en",
    "es",
    "tl",
    "fr",
    "hr",
    "it",
    "nl",
    "pl",
    "pt",
    "ro",
    "sc",
    "sq",
    "sl",
    "sv",
    "vi",
    "tr",
    "ru",
    "uk",
    "ar",
    "hi",
    "mr",
    "ne",
    "bn",
    "as",
    "te",
    "kn",
    "my",
    "zh",
    "ja",
    "ko",
)

# Chrome sends "fil" (or "fil-PH") for Filipino, while our translation code is "tl".
_UI_LOCALE_ALIASES = {"fil": "tl", "fil_ph": "tl"}

_LANGUAGE_TAG_RE = re.compile(r"^[A-Za-z]{1,8}(?:[-_][A-Za-z0-9]{1,8})*$")


def parse_accept_language(header: str) -> list[str]:
    """Parse an HTTP Accept-Language header into Babel locale tags ordered by q-value.

    Preserves region/script subtags (normalizing ``-`` to ``_`` for Babel), respects
    quality weights (preserving header order on ties), and skips wildcards (``*``),
    ``q=0`` exclusions, and malformed entries.
    """
    if not header:
        return []

    weighted: list[tuple[float, int, str]] = []
    for index, raw_entry in enumerate(header.split(",")):
        parts = [part.strip() for part in raw_entry.split(";")]
        tag = parts[0]
        if not tag or tag == "*" or not _LANGUAGE_TAG_RE.match(tag):
            continue

        quality = 1.0
        valid = True
        for param in parts[1:]:
            if not param:
                continue
            key, sep, value = param.partition("=")
            if sep and key.strip().lower() == "q":
                try:
                    quality = float(value.strip())
                except ValueError:
                    valid = False
                    break
                if not (0.0 <= quality <= 1.0):
                    valid = False
                    break
        if not valid or quality <= 0.0:
            continue

        weighted.append((quality, index, tag.replace("-", "_")))

    weighted.sort(key=lambda item: (-item[0], item[1]))
    return [tag for _, _, tag in weighted]


def parse_preferred_lang(accept_language: str) -> str | None:
    """Return the reader's top base language from an HTTP Accept-Language header, or None."""
    preferred = parse_accept_language(accept_language)
    if not preferred:
        return None
    base = preferred[0].split("_", 1)[0].lower()
    return _UI_LOCALE_ALIASES.get(base, base)


def negotiate_ui_locale(accept_language: str) -> str:
    """Return the best supported UI locale for an HTTP Accept-Language header."""
    preferred = parse_accept_language(accept_language)
    if not preferred:
        return "en"

    matched = negotiate_locale(preferred, SUPPORTED_UI_LOCALES, aliases=_UI_LOCALE_ALIASES)
    return matched.lower() if matched else "en"
