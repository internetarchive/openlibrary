from __future__ import annotations

import math
import re
from collections.abc import Iterable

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
                if not math.isfinite(quality) or not (0.0 <= quality <= 1.0):
                    valid = False
                    break
        if not valid or quality <= 0.0:
            continue

        weighted.append((quality, index, tag.replace("-", "_")))

    weighted.sort(key=lambda item: (-item[0], item[1]))
    return [tag for _, _, tag in weighted]


def negotiate_ui_locale(
    accept_language: str,
    available_locales: Iterable[str] = SUPPORTED_UI_LOCALES,
    *,
    default: str = "en",
) -> str:
    """Return the best supported UI locale for an HTTP Accept-Language header."""
    preferred = parse_accept_language(accept_language)
    if not preferred:
        return default

    available = tuple(available_locales)
    matched = negotiate_locale(preferred, available)
    if not matched:
        return default

    canonical = {locale.lower(): locale for locale in available}
    return canonical.get(matched.lower(), default)
