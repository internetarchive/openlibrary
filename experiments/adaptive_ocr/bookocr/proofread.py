"""Build a page for proofreading chosen leaves of one book by hand, to make ground truth.

Usage: python -m bookocr.proofread <item> <leaf,leaf,...>

Writes index.html and one image per leaf under .cache/proofread/<item>/.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

import cv2
import numpy as np

from bookocr import dataset, fetch, hocr, ia

TEMPLATE = Path(__file__).with_name("proofread_page.tmpl")
PAD_X, PAD_Y = 36, 10
"""Scan pixels shown around each line, so letters the OCR clipped stay visible."""
TALL = 1.6
"""A line box this many times the page's usual height has swallowed its neighbours."""


def line_text(line: hocr.Line) -> str:
    return " ".join("".join(c.text for c in word.chars) for word in line.words)


def _rows(lines: list[hocr.Line], height: int) -> list[list[int]]:
    """Top and bottom of the strip to show for each line.

    Pen marks and underlining stretch the OCR's box for a line over the lines
    around it; such a box is cut back to the gap between its neighbours.
    """
    usual = float(np.median([line.bbox[3] - line.bbox[1] for line in lines]))
    rows = []
    for i, line in enumerate(lines):
        top, bottom = line.bbox[1], line.bbox[3]
        if bottom - top > TALL * usual:
            above = [other.bbox[3] for other in lines[:i] if other.bbox[3] - other.bbox[1] <= TALL * usual and other.bbox[3] < bottom]
            below = [other.bbox[1] for other in lines[i + 1 :] if other.bbox[3] - other.bbox[1] <= TALL * usual and other.bbox[1] > top]
            cut_top, cut_bottom = max([top, *above[-1:]]), min([bottom, *below[:1]])
            if cut_bottom - cut_top >= 0.6 * usual:
                top, bottom = cut_top, cut_bottom
        rows.append([max(0, top - PAD_Y), min(height, bottom + PAD_Y)])
    return rows


def _printed_offset(pages: dict[int, hocr.Page]) -> int | None:
    """Leaf number minus printed page number, taken from the running heads that carry one."""
    seen: Counter[int] = Counter()
    for leaf, page in pages.items():
        if page.lines and (found := re.search(r"\b(\d{1,3})\b", line_text(page.lines[0]))):
            seen[leaf - int(found.group(1))] += 1
    return seen.most_common(1)[0][0] if seen else None


def build(item: str, leaves: list[int]) -> Path:
    pages = hocr.load_pages(ia.chocr_path(item))
    offset = dataset._image_offset(item, max(pages.values(), key=hocr.Page.n_chars))
    printed = _printed_offset(pages)
    out = fetch.CACHE / "proofread" / item
    out.mkdir(parents=True, exist_ok=True)
    payload = []
    for leaf in leaves:
        page = pages[leaf]
        grey = cv2.imread(str(ia.page_image(item, leaf + offset)), cv2.IMREAD_GRAYSCALE)
        cv2.imwrite(str(out / f"p{leaf}.jpg"), grey, [cv2.IMWRITE_JPEG_QUALITY, 72])
        lines = [line for line in page.lines if line.words]
        left = max(0, min(line.bbox[0] for line in lines) - PAD_X)
        right = min(page.width, max(line.bbox[2] for line in lines) + PAD_X)
        payload.append(
            {
                "leaf": leaf,
                "label": f"p. {leaf - printed}" if printed is not None else f"scan {leaf}",
                "image": f"p{leaf}.jpg",
                "size": [page.width, page.height],
                "x": [left, right],
                "lines": [{"text": line_text(line), "y": rows} for line, rows in zip(lines, _rows(lines, page.height))],
            }
        )
    meta = ia.metadata(item)["metadata"]
    data = {"item": item, "title": meta.get("title", item), "pages": payload}
    (out / "index.html").write_text(TEMPLATE.read_text().replace("/*DATA*/null", json.dumps(data).replace("</", "<\\/")))
    return out / "index.html"


if __name__ == "__main__":
    print(build(sys.argv[1], [int(leaf) for leaf in sys.argv[2].split(",")]))
