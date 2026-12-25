"""Turn a parsed page into scoreable text, and map ground truth back onto OCR characters."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from rapidfuzz.distance import Levenshtein

from bookocr.textnorm import fold, squeeze

if TYPE_CHECKING:
    from bookocr.hocr import Char, Page

SPACE = -1
JOIN = "\u2060"
"""Appended to an override to glue a word to the one after it (a space the OCR invented)."""


@dataclass(slots=True)
class PageText:
    text: str
    owners: list[int]
    """For each character of `text`, the index of the OCR char it came from, or SPACE."""


def page_chars(page: Page) -> list[Char]:
    return [c for line in page.lines for w in line.words for c in w.chars]


def page_text(page: Page, skip_lines: frozenset[int] = frozenset(), overrides: dict[int, str] | None = None) -> PageText:
    """Reading-order text of a page with line-end hyphenation rejoined.

    :param skip_lines: line indices left out (running heads, page numbers).
    :param overrides: replacement text per OCR char index; "" deletes the char.
    """
    overrides = overrides or {}
    raw: list[str] = []
    owners: list[int] = []
    index = 0
    kept: list[list[list[tuple[int, str]]]] = []
    for li, line in enumerate(page.lines):
        words = []
        for word in line.words:
            chars = []
            for char in word.chars:
                chars.append((index, overrides.get(index, char.text)))
                index += 1
            words.append(chars)
        if li not in skip_lines:
            kept.append(words)
    for li, words in enumerate(kept):
        for wi, chars in enumerate(words):
            for owner, text in chars:
                text = fold(text.rstrip(JOIN))
                raw.extend(text)
                owners.extend([owner] * len(text))
            if wi < len(words) - 1 and not chars[-1][1].endswith(JOIN):
                raw.append(" ")
                owners.append(SPACE)
        if li == len(kept) - 1:
            break
        next_first = fold(kept[li + 1][0][0][1])[:1]
        if raw and raw[-1] == "-" and len(raw) > 1 and raw[-2].isalpha() and next_first.islower():
            raw.pop()
            owners.pop()
        else:
            raw.append(" ")
            owners.append(SPACE)
    text, origin = squeeze("".join(raw))
    return PageText(text, [owners[o] if o >= 0 else SPACE for o in origin])


@dataclass(slots=True)
class Score:
    char_errors: int
    chars: int
    word_errors: int
    words: int


def score(hypothesis: str, truth: str) -> Score:
    hyp_words, true_words = hypothesis.split(), truth.split()
    return Score(Levenshtein.distance(hypothesis, truth), len(truth), Levenshtein.distance(hyp_words, true_words), len(true_words))


def choose_skipped_lines(page: Page, truth: str, max_top: int = 3, max_bottom: int = 2) -> frozenset[int]:
    """Lines at the page edges that the ground truth leaves out (running heads, folios, signatures).

    Chosen once from the untouched OCR so every corrected variant is scored on the same lines.
    """
    n = len(page.lines)
    best: tuple[int, int, frozenset[int]] | None = None
    for top in range(min(max_top, n) + 1):
        for bottom in range(min(max_bottom, n - top) + 1):
            skipped = frozenset(range(top)) | frozenset(range(n - bottom, n))
            if len(skipped) >= n:
                continue
            errors = Levenshtein.distance(page_text(page, skipped).text, truth)
            if best is None or (errors, top + bottom) < best[:2]:
                best = (errors, top + bottom, skipped)
    return best[2] if best else frozenset()


@dataclass(slots=True)
class Truth:
    positional: dict[int, str]
    """OCR char index -> its true text, where the alignment is one-to-one."""
    blocks: dict[tuple[int, int], str]
    """(first, last) OCR char index -> true text, where a run of chars maps to a different-length string."""

    def of(self, first: int, last: int) -> str | None:
        """True text of the OCR chars first..last inclusive, or None when the alignment can't say."""
        if (first, last) in self.blocks:
            return self.blocks[(first, last)]
        parts = []
        for i in range(first, last + 1):
            if i in self.positional:
                parts.append(self.positional[i])
            elif (i, i) in self.blocks:
                parts.append(self.blocks[(i, i)])
            else:
                return None
        return "".join(parts)


def truth_for(ocr: PageText, truth: str) -> Truth:
    pieces: dict[int, list[str]] = {}
    unclear: set[int] = set()
    blocks: dict[tuple[int, int], str] = {}
    # rapidfuzz emits 1:1 replaces and pure inserts/deletes separately; a
    # misread like "m" for "rn" only shows up once neighbouring ops are merged.
    merged: list[list] = []
    for tag, i1, i2, j1, j2 in Levenshtein.opcodes(ocr.text, truth):
        if tag != "equal" and merged and merged[-1][0] != "equal":
            merged[-1][0] = "mixed" if merged[-1][0] != tag else tag
            merged[-1][2], merged[-1][4] = i2, j2
        else:
            merged.append([tag, i1, i2, j1, j2])
    for tag, i1, i2, j1, j2 in merged:
        owners = ocr.owners[i1:i2]
        if tag in ("equal", "replace"):
            for k, owner in enumerate(owners):
                if owner == SPACE:
                    continue
                if truth[j1 + k] == " ":
                    unclear.add(owner)
                else:
                    pieces.setdefault(owner, []).append(truth[j1 + k])
        elif tag == "insert":
            continue
        else:
            unclear.update(o for o in owners if o != SPACE)
            # A misread mark often drags a neighbouring space into the block (` 5` for `;`).
            while owners and owners[0] == SPACE:
                owners = owners[1:]
            while owners and owners[-1] == SPACE:
                owners = owners[:-1]
            if owners and SPACE not in owners and " " not in truth[j1:j2]:
                blocks[(owners[0], owners[-1])] = truth[j1:j2]
    positional = {o: "".join(p) for o, p in pieces.items() if o not in unclear}
    return Truth(positional, blocks)
