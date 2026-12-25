"""Cut every OCR character, and every adjacent pair, out of the page images.

Crops are placed on a canvas whose scale and vertical position are fixed
relative to each line's baseline and x-height, so a full stop and an
apostrophe, or `c` and `C`, stay distinguishable after normalisation.
Pairs exist so the model can weigh `rn` against `m` and `cl` against `d`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import cv2
import numpy as np

if TYPE_CHECKING:
    from pathlib import Path

    from bookocr.hocr import Line, Page

HEIGHT, WIDTH = 32, 48
ABOVE, BELOW = 1.9, 0.8
"""Canvas extent above and below the baseline, in x-heights."""
_DESCENDING = set("gjpqyQ,;()[]{}/|§¶_")
_RAISED = set("'\"‘’“”*^°`-—–~")  # noqa: RUF001
_XHEIGHT = set("acemnorsuvwxz")
_TALL = set("bdfhklABCDEFGHIJKLMNOPRSTUVWXYZ0123456789")


@dataclass
class Units:
    """Flat table of single-character and two-character crops for a set of pages."""

    images: np.ndarray
    leaf: np.ndarray
    first: np.ndarray
    """Index of the unit's first char within its page (as numbered by `align.page_chars`)."""
    size: np.ndarray
    """1 for a single character, 2 for an adjacent pair."""
    label: np.ndarray
    conf: np.ndarray
    line: np.ndarray
    word: np.ndarray
    """Page-local word number, to group a word's units."""


def _line_metrics(line: Line) -> tuple[float, float]:
    chars = [c for w in line.words for c in w.chars]
    resting = [c.y1 for c in chars if c.text not in _DESCENDING and c.text not in _RAISED] or [c.y1 for c in chars]
    baseline = float(np.median(resting))
    small = [baseline - c.y0 for c in chars if c.text in _XHEIGHT]
    tall = [baseline - c.y0 for c in chars if c.text in _TALL]
    if len(small) >= 3:
        xheight = float(np.median(small))
    elif tall:
        xheight = float(np.median(tall)) * 0.68
    else:
        xheight = float(np.median([c.y1 - c.y0 for c in chars])) * 0.7
    return baseline, max(xheight, 6.0)


def _ink(image_path: Path, page: Page) -> np.ndarray:
    grey = cv2.imread(str(image_path), cv2.IMREAD_GRAYSCALE)
    if grey.shape != (page.height, page.width):
        grey = cv2.resize(grey, (page.width, page.height), interpolation=cv2.INTER_AREA)
    sample = grey[::8, ::8]
    paper, ink = np.percentile(sample, 80), np.percentile(sample, 0.5)
    scaled = (paper - grey.astype(np.float32)) / max(paper - ink, 30.0)
    return np.clip(scaled * 255.0, 0, 255).astype(np.uint8)


def _crop(ink: np.ndarray, x0: int, x1: int, baseline: float, xheight: float) -> np.ndarray:
    top, bottom = round(baseline - ABOVE * xheight), round(baseline + BELOW * xheight)
    x0, x1 = max(0, x0 - 1), min(ink.shape[1], x1 + 1)
    window = np.zeros((bottom - top, max(1, x1 - x0)), np.uint8)
    y_from, y_to = max(0, top), min(ink.shape[0], bottom)
    if y_to > y_from and x1 > x0:
        window[y_from - top : y_to - top] = ink[y_from:y_to, x0:x1]
    width = min(WIDTH, max(1, round(window.shape[1] * HEIGHT / window.shape[0])))
    canvas = np.zeros((HEIGHT, WIDTH), np.uint8)
    offset = (WIDTH - width) // 2
    canvas[:, offset : offset + width] = cv2.resize(window, (width, HEIGHT), interpolation=cv2.INTER_AREA)
    return canvas


def extract_page(page: Page, image_path: Path) -> dict[str, list]:
    ink = _ink(image_path, page)
    rows: dict[str, list] = {k: [] for k in ("images", "first", "size", "label", "conf", "line", "word")}
    index = word_no = 0
    for line_no, line in enumerate(page.lines):
        baseline, xheight = _line_metrics(line)
        for word in line.words:
            for k, char in enumerate(word.chars):
                spans = [(char.x0, char.x1, char.text, char.conf, 1)]
                if k + 1 < len(word.chars):
                    nxt = word.chars[k + 1]
                    spans.append((char.x0, nxt.x1, char.text + nxt.text, min(char.conf, nxt.conf), 2))
                for x0, x1, label, conf, size in spans:
                    if x1 <= x0:
                        continue
                    rows["images"].append(_crop(ink, x0, x1, baseline, xheight))
                    rows["first"].append(index + k)
                    rows["size"].append(size)
                    rows["label"].append(label)
                    rows["conf"].append(conf)
                    rows["line"].append(line_no)
                    rows["word"].append(word_no)
            index += len(word.chars)
            word_no += 1
    return rows


def extract(pages: dict[int, Page], images: dict[int, Path]) -> Units:
    columns: dict[str, list] = {k: [] for k in ("images", "leaf", "first", "size", "label", "conf", "line", "word")}
    for leaf in sorted(pages):
        rows = extract_page(pages[leaf], images[leaf])
        columns["leaf"].extend([leaf] * len(rows["first"]))
        for key, values in rows.items():
            columns[key].extend(values)
    return Units(
        images=np.stack(columns["images"]) if columns["images"] else np.zeros((0, HEIGHT, WIDTH), np.uint8),
        leaf=np.array(columns["leaf"], np.int32),
        first=np.array(columns["first"], np.int32),
        size=np.array(columns["size"], np.int8),
        label=np.array(columns["label"], dtype=object),
        conf=np.array(columns["conf"], np.float32),
        line=np.array(columns["line"], np.int32),
        word=np.array(columns["word"], np.int32),
    )
