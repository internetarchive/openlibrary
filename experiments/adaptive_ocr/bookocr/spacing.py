"""Word-boundary repairs from the gaps between character boxes.

Each line's own word gaps set the scale, because justified type stretches
them line by line. A gap alone is weak evidence, so every change must also
turn a non-word into words (or the reverse).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from bookocr.align import JOIN
from bookocr.edits import Edit
from bookocr.glyphs import _line_metrics

if TYPE_CHECKING:
    from bookocr.dataset import Book
    from bookocr.language import Lexicon


def _part(lexicon: Lexicon, text: str) -> float:
    plausibility = lexicon.plausibility(text)
    return 9.0 if plausibility is None else plausibility


def candidates(book: Book, lexicon: Lexicon) -> list[Edit]:
    """Possible missing and spurious spaces. `margin` is the gap as a fraction of the line's typical word gap."""
    found: list[Edit] = []
    for leaf, page in book.pages.items():
        page_gaps = [b.chars[0].x0 - a.chars[-1].x1 for line in page.lines for a, b in zip(line.words, line.words[1:])]
        page_gap = float(np.median(page_gaps)) if page_gaps else 0.0
        index = 0
        for line in page.lines:
            _, xheight = _line_metrics(line)
            gaps = [b.chars[0].x0 - a.chars[-1].x1 for a, b in zip(line.words, line.words[1:])]
            word_gap = max(float(np.median(gaps)) if len(gaps) >= 3 else page_gap, 0.25 * xheight)
            for w, word in enumerate(line.words):
                text = "".join(c.text for c in word.chars)
                whole = lexicon.plausibility(text) or 0.0
                for k in range(len(word.chars) - 1):
                    gap = (word.chars[k + 1].x0 - word.chars[k].x1) / word_gap
                    if gap < 0.3:
                        continue
                    left, right = "".join(c.text for c in word.chars[: k + 1]), "".join(c.text for c in word.chars[k + 1 :])
                    gain = min(_part(lexicon, left), _part(lexicon, right)) - whole
                    old = word.chars[k].text
                    found.append(Edit(leaf, index + k, 1, old, old + " ", "spacing", gap, max(-4.0, min(4.0, gain))))
                if w + 1 < len(line.words):
                    nxt = line.words[w + 1]
                    gap = (nxt.chars[0].x0 - word.chars[-1].x1) / word_gap
                    after = "".join(c.text for c in nxt.chars)
                    here, there = lexicon.plausibility(text), lexicon.plausibility(after)
                    if gap <= 0.6 and here is not None and there is not None:
                        gain = (lexicon.plausibility(text + after) or 0.0) - min(here, there)
                        old = word.chars[-1].text
                        found.append(Edit(leaf, index + len(word.chars) - 1, 1, old, old + JOIN, "spacing", gap, max(-4.0, min(4.0, gain))))
                index += len(word.chars)
    return found


def accept(found: list[Edit], split_gap: float = 0.45, sure_gap: float = 0.7, join_gap: float = 0.4, min_gain: float = 1.0) -> list[Edit]:
    """A word-sized gap is enough on its own unless the split makes the text less plausible; a smaller one needs language support."""
    accepted = []
    for edit in found:
        if edit.new.endswith(JOIN):
            keep = edit.margin <= join_gap and edit.gain >= min_gain
        else:
            keep = (edit.margin >= split_gap and edit.gain >= min_gain) or (edit.margin >= sure_gap and edit.gain >= 0)
        if keep:
            accepted.append(edit)
    return accepted
