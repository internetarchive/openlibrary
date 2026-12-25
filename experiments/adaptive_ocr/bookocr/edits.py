"""Proposed changes to the OCR text, and how they are applied, judged and scored."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

from bookocr.align import Score, Truth, page_chars, page_text, score, truth_for

if TYPE_CHECKING:
    from bookocr.dataset import Book


@dataclass(slots=True)
class Edit:
    leaf: int
    first: int
    """Index of the first OCR char replaced, as numbered by `align.page_chars`."""
    size: int
    old: str
    new: str
    source: str
    margin: float = 0.0
    """Visual evidence: log-odds of `new` over `old` from the book's glyph model."""
    gain: float = 0.0
    """Language evidence: change in word plausibility, in Zipf units."""


Overrides = dict[int, dict[int, str]]


def to_overrides(edits: list[Edit]) -> Overrides:
    """Per-leaf replacement text per OCR char. Earlier edits win where two touch the same char.

    Spacing edits only add a suffix, so they stack on top of whatever else changed that char.
    """
    overrides: Overrides = {}
    for edit in edits:
        if edit.source == "spacing":
            continue
        page = overrides.setdefault(edit.leaf, {})
        span = range(edit.first, edit.first + edit.size)
        if any(i in page for i in span):
            continue
        page[edit.first] = edit.new
        for i in span[1:]:
            page[i] = ""
    for edit in edits:
        if edit.source == "spacing":
            page = overrides.setdefault(edit.leaf, {})
            page[edit.first] = page.get(edit.first, edit.old) + edit.new[len(edit.old) :]
    return overrides


class BookText:
    """Word-level view of a book's OCR, for asking what word an edit would produce."""

    def __init__(self, book: Book):
        self._chars: dict[int, list[str]] = {}
        self._word_span: dict[int, list[tuple[int, int]]] = {}
        for leaf, page in book.pages.items():
            self._chars[leaf] = [c.text for c in page_chars(page)]
            spans, index = [], 0
            for line in page.lines:
                for word in line.words:
                    spans.extend([(index, index + len(word.chars))] * len(word.chars))
                    index += len(word.chars)
            self._word_span[leaf] = spans

    def word(self, leaf: int, char: int, replace: dict[int, str] | None = None) -> str:
        start, end = self._word_span[leaf][char]
        chars = self._chars[leaf]
        if not replace:
            return "".join(chars[start:end])
        return "".join(replace.get(i, chars[i]) for i in range(start, end))

    def word_after(self, edit: Edit) -> str:
        replace = {edit.first: edit.new} | dict.fromkeys(range(edit.first + 1, edit.first + edit.size), "")
        return self.word(edit.leaf, edit.first, replace)


class Judge:
    """Scores text and individual edits against ground truth."""

    def __init__(self, book: Book):
        self.book = book
        self._base: dict[int, int] = {}
        self._truth: dict[int, Truth] = {leaf: truth_for(page_text(book.pages[leaf], book.skipped[leaf]), text) for leaf, text in book.truth.items()}

    def truth(self, leaf: int, first: int, size: int = 1) -> str | None:
        return self._truth[leaf].of(first, first + size - 1) if leaf in self._truth else None

    def verdict(self, edit: Edit) -> str:
        """'fix', 'harm' or 'neutral' by rescoring the page with only this edit applied; 'unknown' without ground truth."""
        if edit.leaf not in self.book.truth:
            return "unknown"
        page, skipped, truth = self.book.pages[edit.leaf], self.book.skipped[edit.leaf], self.book.truth[edit.leaf]
        if edit.leaf not in self._base:
            self._base[edit.leaf] = score(page_text(page, skipped).text, truth).char_errors
        after = score(page_text(page, skipped, to_overrides([edit]).get(edit.leaf)).text, truth).char_errors
        change = after - self._base[edit.leaf]
        return "fix" if change < 0 else "harm" if change > 0 else "neutral"

    def verdicts(self, edits: list[Edit], leaves: list[int]) -> Counter:
        wanted = set(leaves)
        return Counter(self.verdict(e) for e in edits if e.leaf in wanted)

    def score(self, overrides: Overrides, leaves: list[int]) -> Score:
        total = Score(0, 0, 0, 0)
        for leaf in leaves:
            text = page_text(self.book.pages[leaf], self.book.skipped[leaf], overrides.get(leaf)).text
            s = score(text, self.book.truth[leaf])
            total = Score(total.char_errors + s.char_errors, total.chars + s.chars, total.word_errors + s.word_errors, total.words + s.words)
        return total
