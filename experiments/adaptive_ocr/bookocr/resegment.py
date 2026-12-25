"""Find each character's place in the scan again, for engines whose character boxes are unreliable.

Tesseract's neural recogniser reads a line as a whole and reports character
boxes as a by-product; they overlap, drift across neighbouring letters or are
evenly spaced guesses, and its word boxes often run on into the next word.
The ink itself says where the letters are: in clean type nearly every letter
is one connected shape, so a line's characters are matched in order to the
line's shapes.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

import cv2
import numpy as np

from bookocr.hocr import Char, Line, Page, Word

MIN_AREA = 6
"""Ink shapes smaller than this many pixels are specks."""
DOUBLE = set('"“”„‟«»')
"""Marks printed as two separate shapes."""
MAX_GROUP = 4
BAND = 14
"""How far, in shapes, a character may sit from its proportional place in the line."""
PENALTY = 0.25
"""Cost of each extra letter in a shape, or extra shape in a letter, in typical letter widths."""
SKIP = 0.6
"""Cost of ignoring a shape as a stray mark, in typical letter widths, on top of its own width."""


@dataclass(slots=True)
class Shape:
    x0: int
    y0: int
    x1: int
    y1: int


def _shapes(stats: np.ndarray, centres: np.ndarray, boxes: list[tuple[int, int, int, int]]) -> list[Shape]:
    """Ink shapes centred inside any of a line's word boxes, left to right, with stacked parts (dots, accents) joined."""
    inside = np.zeros(len(stats), bool)
    for x0, y0, x1, y1 in boxes:
        inside |= (centres[:, 0] >= x0) & (centres[:, 0] < x1) & (centres[:, 1] >= y0) & (centres[:, 1] < y1)
    found = sorted((Shape(int(s[0]), int(s[1]), int(s[0] + s[2]), int(s[1] + s[3])) for s in stats[inside]), key=lambda shape: shape.x0)
    joined: list[Shape] = []
    for shape in found:
        last = joined[-1] if joined else None
        if last and min(shape.x1, last.x1) - shape.x0 > 0.5 * min(shape.x1 - shape.x0, last.x1 - last.x0):
            joined[-1] = Shape(last.x0, min(last.y0, shape.y0), max(last.x1, shape.x1), max(last.y1, shape.y1))
        else:
            joined.append(shape)
    return joined


def _span(shapes: list[Shape]) -> Shape:
    return Shape(shapes[0].x0, min(s.y0 for s in shapes), shapes[-1].x1, max(s.y1 for s in shapes))


def _one_to_one(text: str, shapes: list[Shape]) -> list[Shape] | None:
    """A box per character when the shapes account for the characters exactly."""
    if sum(2 if c in DOUBLE else 1 for c in text) != len(shapes):
        return None
    boxes, at = [], 0
    for c in text:
        take = 2 if c in DOUBLE else 1
        boxes.append(_span(shapes[at : at + take]))
        at += take
    return boxes


def _by_width(text: str, shapes: list[Shape], expected: dict[str, float], typical: float) -> list[Shape] | None:
    """A box per character where letters touch, have broken up or sit among stray marks.

    Characters and shapes are aligned in order by expected width; a shape may
    hold several touching letters, a letter may be several shapes, and a shape
    may be passed over. Widths are compared after scaling to this line, so
    smaller type such as footnotes needs no widths of its own.
    """
    want = [expected.get(c, typical) for c in text]
    wide = [s.x1 - s.x0 for s in shapes]
    n, m = len(text), len(shapes)
    scale = sum(wide) / sum(want)
    unit = scale * typical
    moves = [(k, 1) for k in range(1, MAX_GROUP + 1)] + [(1, k) for k in range(2, MAX_GROUP)]
    cost = np.full((n + 1, m + 1), np.inf)
    back: dict[tuple[int, int], tuple[int, int]] = {}
    cost[0, 0] = 0.0
    for i in range(n + 1):
        centre = round(i * m / max(1, n))
        for j in range(max(1, centre - BAND), min(m, centre + BAND) + 1):
            best, how = cost[i, j - 1] + min(wide[j - 1], unit) + SKIP * unit, (0, 1)
            for chars, parts in moves:
                if chars > i or parts > j:
                    continue
                before = cost[i - chars, j - parts]
                if before >= best:
                    continue
                step = abs(shapes[j - 1].x1 - shapes[j - parts].x0 - scale * sum(want[i - chars : i])) + PENALTY * unit * (chars + parts - 2)
                if before + step < best:
                    best, how = before + step, (chars, parts)
            if np.isfinite(best):
                cost[i, j], back[i, j] = best, how
    if not np.isfinite(cost[n, m]):
        return None
    boxes: list[Shape] = []
    i, j = n, m
    while j > 0:
        chars, parts = back[i, j]
        if chars:
            whole = _span(shapes[j - parts : j])
            shares = np.cumsum([0.0, *want[i - chars : i]]) / sum(want[i - chars : i])
            cuts = [round(whole.x0 + share * (whole.x1 - whole.x0)) for share in shares]
            boxes[:0] = [Shape(cuts[k], whole.y0, max(cuts[k] + 1, cuts[k + 1]), whole.y1) for k in range(chars)]
        i, j = i - chars, j - parts
    return boxes if i == 0 else None


def resegment(pages: dict[int, Page], images: dict, log=print) -> dict[int, Page]:
    """The same pages with character boxes taken from the ink wherever a line's shapes can be matched to its text."""
    found: dict[tuple[int, int], list[Shape]] = {}
    for leaf, page in pages.items():
        grey = cv2.imread(str(images[leaf]), cv2.IMREAD_GRAYSCALE)
        _, ink = cv2.threshold(grey, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        _, _, stats, centres = cv2.connectedComponentsWithStats(ink, connectivity=8)
        keep = stats[:, cv2.CC_STAT_AREA] >= MIN_AREA
        keep[0] = False
        stats, centres = stats[keep], centres[keep]
        for li, line in enumerate(page.lines):
            word_boxes = [word.bbox for word in line.words if word.bbox]
            if len(word_boxes) == len(line.words) and all(len(c.text) == 1 for word in line.words for c in word.chars):
                found[leaf, li] = _shapes(stats, centres, word_boxes)

    def text_of(leaf: int, li: int) -> str:
        return "".join(c.text for word in pages[leaf].lines[li].words for c in word.chars)

    widths: dict[str, list[int]] = defaultdict(list)
    settled: dict[tuple[int, int], list[Shape]] = {}
    for key, shapes in found.items():
        if exact := _one_to_one(text_of(*key), shapes):
            settled[key] = exact
            for c, box in zip(text_of(*key), exact):
                widths[c].append(box.x1 - box.x0)
    expected = {c: float(np.median(w)) for c, w in widths.items() if len(w) >= 5}
    typical = float(np.median(list(expected.values()))) if expected else 1.0

    counts: dict[str, int] = defaultdict(int)
    out: dict[int, Page] = {}
    for leaf, page in pages.items():
        lines = []
        for li, line in enumerate(page.lines):
            placed, how = settled.get((leaf, li)), "one shape per letter"
            shapes = found.get((leaf, li), [])
            if placed is None and shapes and abs(len(shapes) - len(text_of(leaf, li))) <= max(4, len(shapes) // 3):
                placed, how = _by_width(text_of(leaf, li), shapes, expected, typical), "matched by width"
            if placed is None:
                lines.append(line)
                counts["left as the engine gave them"] += len(text_of(leaf, li))
                continue
            counts[how] += len(placed)
            words, at = [], 0
            for word in line.words:
                mine = placed[at : at + len(word.chars)]
                at += len(word.chars)
                words.append(Word([Char(c.text, b.x0, b.y0, b.x1, b.y1, c.conf) for c, b in zip(word.chars, mine)], word.bbox))
            lines.append(Line(words, line.bbox))
        out[leaf] = Page(leaf, page.width, page.height, lines)
    total = max(1, sum(counts.values()))
    log("  character boxes: " + ", ".join(f"{100 * n / total:.1f}% {how}" for how, n in sorted(counts.items(), key=lambda kv: -kv[1])))
    return out
