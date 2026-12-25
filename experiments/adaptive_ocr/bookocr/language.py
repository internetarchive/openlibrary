"""Word plausibility, from general English frequencies plus the book's own vocabulary."""

from __future__ import annotations

from collections import Counter
from functools import lru_cache
from typing import TYPE_CHECKING

from wordfreq import zipf_frequency

if TYPE_CHECKING:
    from bookocr.hocr import Page

BOOK_WORD_FLOOR = 3.0
"""Plausibility given to a string the book repeats but the dictionary lacks (names, coinages)."""


def key(text: str) -> str | None:
    """A word stripped of surrounding punctuation and lowercased; None for tokens with no letters."""
    stripped = text.strip("\"'.,;:!?()[]{}—-*†‡§¶“”‘’«»")  # noqa: RUF001
    return stripped.lower() if any(ch.isalpha() for ch in stripped) else None


@lru_cache(maxsize=500_000)
def _general(word: str) -> float:
    return zipf_frequency(word, "en")


class Lexicon:
    def __init__(self, pages: dict[int, Page], min_count: int = 4):
        counts: Counter[str] = Counter()
        for page in pages.values():
            for line in page.lines:
                for word in line.words:
                    if k := key("".join(c.text for c in word.chars)):
                        counts[k] += 1
        self._recurring = {w for w, n in counts.items() if n >= min_count}

    def plausibility(self, text: str) -> float | None:
        """Zipf-scale frequency (0 unknown, ~7 for 'the'); None when the token isn't a word at all.

        A recurring non-dictionary string gets only a modest floor: enough to
        protect a character's name, not enough to protect a misreading the
        engine makes consistently.
        """
        if (word := key(text)) is None:
            return None
        if (general := _general(word)) > 0:
            return general
        return BOOK_WORD_FLOOR if word in self._recurring else 0.0

    def gain(self, before: str, after: str) -> float:
        a, b = self.plausibility(before), self.plausibility(after)
        if a is None and b is None:
            return 0.0
        return max(-4.0, min(4.0, (b or 0.0) - (a or 0.0)))
