"""Build a self-contained page that asks a volunteer this book's top questions.

Usage: python -m bookocr.prototype <item> [n_questions]
"""

from __future__ import annotations

import base64
import json
import pickle
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import cv2
import numpy as np

from bookocr import analysis, dataset, fetch, ia
from bookocr.align import page_chars
from bookocr.glyphs import _line_metrics

if TYPE_CHECKING:
    from bookocr.questions import Question

CELL_W, CELL_H, SAMPLES = 300, 76, 8
MARK = (15, 72, 217)
"""BGR of the box drawn round the glyph in question."""
TEMPLATE = Path(__file__).with_name("prototype_page.tmpl")


def _sample(grey: np.ndarray, page, line_no: int, first: int, size: int) -> np.ndarray:
    chars = page_chars(page)[first : first + size]
    baseline, xheight = _line_metrics(page.lines[line_no])
    x0, x1 = min(c.x0 for c in chars), max(c.x1 for c in chars)
    top, bottom = round(baseline - 2.3 * xheight), round(baseline + 1.3 * xheight)
    left = round((x0 + x1) / 2 - (bottom - top) * CELL_W / CELL_H / 2)
    right = left + round((bottom - top) * CELL_W / CELL_H)
    strip = np.full((bottom - top, right - left), 255, np.uint8)
    ys, ye, xs, xe = max(0, top), min(grey.shape[0], bottom), max(0, left), min(grey.shape[1], right)
    if ye > ys and xe > xs:
        strip[ys - top : ye - top, xs - left : xe - left] = grey[ys:ye, xs:xe]
    scale = CELL_H / strip.shape[0]
    cell = cv2.cvtColor(cv2.resize(strip, (CELL_W, CELL_H), interpolation=cv2.INTER_AREA), cv2.COLOR_GRAY2BGR)
    a, b = round((x0 - left) * scale) - 3, round((x1 - left) * scale) + 3
    faded = (255 - (255 - cell.astype(np.float32)) * 0.5).astype(np.uint8)
    faded[:, max(0, a) : b] = cell[:, max(0, a) : b]
    cv2.rectangle(faded, (a, round((min(c.y0 for c in chars) - top) * scale) - 4), (b, round((max(c.y1 for c in chars) - top) * scale) + 4), MARK, 2)
    return faded


def build(item: str, n_questions: int = 20) -> Path:
    entry = next(e for e in dataset.manifest() if e["item"] == item)
    book = dataset.load_book(entry)
    units = analysis.analyse(book).units
    images = book.images()
    asked: list[Question] = pickle.loads((fetch.CACHE / "state" / f"{item}.pkl").read_bytes())["questions"]
    rng = np.random.default_rng(0)
    loaded: dict[int, np.ndarray] = {}
    payload = []
    for number, question in enumerate(asked[:n_questions]):
        shown = [question.members[i] for i in sorted(rng.choice(len(question.members), min(SAMPLES, len(question.members)), replace=False))]
        cells = []
        for u in shown:
            leaf = int(units.leaf[u])
            if leaf not in loaded:
                loaded[leaf] = cv2.imread(str(images[leaf]), cv2.IMREAD_GRAYSCALE)
            cells.append(_sample(loaded[leaf], book.pages[leaf], int(units.line[u]), int(units.first[u]), question.size))
        _, jpeg = cv2.imencode(".jpg", np.vstack(cells), [cv2.IMWRITE_JPEG_QUALITY, 82])
        payload.append(
            {
                "question": number,
                "label": question.label,
                "suggestions": [s for s in question.suggestions if s != question.label],
                "count": len(question.members),
                "pages": len({int(units.leaf[u]) for u in question.members}),
                "samples": len(cells),
                "sprite": "data:image/jpeg;base64," + base64.b64encode(jpeg.tobytes()).decode(),
            }
        )
    meta = ia.metadata(item)["metadata"]
    data = {"item": item, "title": meta.get("title", item), "year": entry["year"], "cell": [CELL_W, CELL_H], "questions": payload}
    out = fetch.CACHE / "prototype" / f"{item}.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(TEMPLATE.read_text().replace("/*DATA*/null", json.dumps(data).replace("</", "<\\/")))
    return out


if __name__ == "__main__":
    print(build(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 20))
