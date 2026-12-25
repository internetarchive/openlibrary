"""Per-book glyph extraction and model predictions, cached because they are the slow part."""

from __future__ import annotations

import pickle
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from bookocr import fetch, glyphs, model

if TYPE_CHECKING:
    from bookocr.dataset import Book
    from bookocr.glyphs import Units
    from bookocr.model import Predictions


@dataclass
class Analysis:
    units: Units
    preds: Predictions


def analyse(book: Book, log=print) -> Analysis:
    path = fetch.CACHE / "analysis" / f"{book.item}.pkl"
    if path.exists():
        return pickle.loads(path.read_bytes())
    started = time.time()
    units = glyphs.extract(book.pages, book.images())
    log(f"  {len(units.label):,} glyph units from {len(book.pages)} pages ({time.time() - started:.0f}s)")
    preds = model.cross_fit(units, log=log)
    log(f"  model fitted ({time.time() - started:.0f}s)")
    result = Analysis(units, preds)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(pickle.dumps(result, protocol=5))
    return result
