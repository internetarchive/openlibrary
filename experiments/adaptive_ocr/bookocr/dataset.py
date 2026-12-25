"""Assemble one benchmark book: OCR pages, page images and aligned ground truth."""

from __future__ import annotations

import gzip
import json
import pickle
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from bookocr import fetch, hocr, ia, resegment, wikisource
from bookocr.align import choose_skipped_lines, page_text, score
from bookocr.hocr import Page
from bookocr.textnorm import normalize

MANIFEST = Path(__file__).resolve().parent.parent / "benchmark" / "books.json"
MIN_CHARS = 600
MAX_BASELINE_CER = 0.25


@dataclass
class Book:
    item: str
    year: int
    engine: str
    pages: dict[int, Page]
    truth: dict[int, str] = field(default_factory=dict)
    """Normalised ground truth per leaf, for leaves that have any."""
    skipped: dict[int, frozenset[int]] = field(default_factory=dict)
    oracle: list[int] = field(default_factory=list)
    """Ground-truth leaves a simulated volunteer is allowed to see."""
    held_out: list[int] = field(default_factory=list)
    """Ground-truth leaves used only for scoring."""

    @property
    def leaves(self) -> list[int]:
        return sorted(self.pages)

    def images(self) -> dict[int, Path]:
        offset = _image_offset(self.item, max(self.pages.values(), key=Page.n_chars))
        with ThreadPoolExecutor(4) as pool:
            return dict(zip(self.leaves, pool.map(lambda leaf: ia.page_image(self.item, leaf + offset), self.leaves)))


def _image_offset(item: str, page: Page) -> int:
    """How far the item's image numbering is shifted from its hOCR page order.

    Older items number their scans from 0001, newer ones from 0000. The right
    shift is the one whose image has ink inside this page's character boxes.
    """

    def ink_in_boxes(offset: int) -> float:
        try:
            grey = cv2.imread(str(ia.page_image(item, page.leaf + offset)), cv2.IMREAD_GRAYSCALE)
        except Exception:  # noqa: BLE001
            return 0.0
        sx, sy = grey.shape[1] / page.width, grey.shape[0] / page.height
        boxes = [grey[int(c.y0 * sy) : int(c.y1 * sy), int(c.x0 * sx) : int(c.x1 * sx)] for line in page.lines for w in line.words for c in w.chars]
        return float(np.mean([255 - b.mean() for b in boxes[:800] if b.size]))

    return max((0, 1, -1), key=ink_in_boxes)


def _locate_characters(book: Book) -> None:
    """Replace character boxes that the engine only guessed at; see resegment."""
    if not book.engine.lower().startswith("tesseract"):
        return
    cached = fetch.CACHE / "resegment" / f"{book.item}.pkl"
    if cached.exists():
        located = pickle.loads(cached.read_bytes())
        if set(located) == set(book.pages):
            book.pages = located
            return
    book.pages = resegment.resegment(book.pages, book.images())
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(pickle.dumps(book.pages, protocol=5))


def manifest() -> list[dict]:
    """Benchmark books that have ground truth to score against."""
    return [entry for entry in json.loads(MANIFEST.read_text()) if "index" in entry or _truth_file(entry).exists()]


def _truth_file(entry: dict) -> Path:
    return MANIFEST.parent / entry["truth"]


def _load_proofread(entry: dict) -> Book:
    """A book whose ground truth is a handful of pages proofread by hand.

    The whole book is kept so the glyph model sees all of its type; only the
    proofread leaves are scored.
    """
    item = entry["item"]
    all_pages = hocr.load_pages(ia.chocr_path(item))
    book = Book(item=item, year=entry["year"], engine=_engine(item), pages={leaf: page for leaf, page in all_pages.items() if page.n_chars() >= MIN_CHARS})
    proofread = json.loads(_truth_file(entry).read_text())["pages"] if _truth_file(entry).exists() else {}
    for leaf, sheet in proofread.items():
        if sheet.get("done") and int(leaf) in book.pages:
            book.truth[int(leaf)] = normalize("\n".join(sheet["lines"]))
            book.skipped[int(leaf)] = frozenset()
    book.oracle = [leaf for leaf in entry["tune"] if leaf in book.truth]
    book.held_out = [leaf for leaf in entry["held_out"] if leaf in book.truth]
    _locate_characters(book)
    return book


def _evenly(items: list[int], n: int) -> list[int]:
    if len(items) <= n:
        return items
    return [items[round(i * (len(items) - 1) / (n - 1))] for i in range(n)]


def _engine(item: str) -> str:
    with gzip.open(ia.chocr_path(item), "rt", encoding="utf-8") as stream:
        head = stream.read(2000)
    found = re.search(r'name="ocr-system" content="([^"]*)"', head)
    return found.group(1) if found else "unknown"


def _assemble(book: Book, all_pages: dict[int, Page], leaf_of: dict[int, int], texts: dict[int, str]) -> None:
    book.pages, book.truth, book.skipped = {}, {}, {}
    for number, text in texts.items():
        leaf = leaf_of.get(number)
        truth = normalize(text)
        if leaf is None or leaf not in all_pages or not truth:
            continue
        page = all_pages[leaf]
        skipped = choose_skipped_lines(page, truth)
        result = score(page_text(page, skipped).text, truth)
        if result.char_errors / max(1, result.chars) <= MAX_BASELINE_CER:
            book.pages[leaf], book.truth[leaf], book.skipped[leaf] = page, truth, skipped


def load_book(entry: dict, n_pages: int = 120) -> Book:
    if "truth" in entry:
        return _load_proofread(entry)
    item = entry["item"]
    all_pages = hocr.load_pages(ia.chocr_path(item))
    quality = wikisource.page_quality(entry["index"])
    leaves_in_pdf = ia.access_leaves(item) or sorted(all_pages)
    want = wikisource.VALIDATED if sum(q == wikisource.VALIDATED for q in quality.values()) >= n_pages else wikisource.PROOFREAD
    candidates = [
        n for n, level in sorted(quality.items()) if level >= want and 0 < n <= len(leaves_in_pdf) and all_pages[leaves_in_pdf[n - 1]].n_chars() >= MIN_CHARS
    ]
    chosen = _evenly(candidates, n_pages)
    texts = wikisource.page_texts(entry["index"], chosen)
    book = Book(item=item, year=entry["year"], engine=_engine(item), pages={})
    # Wikisource numbers pages by position in its own file, which is usually but
    # not always the Archive's PDF; a constant shift is detected from the text itself.
    for shift in (0, 1, -1, 2, -2, 3, -3, 4, -4, 5, -5, 6, -6):
        leaf_of = {n: leaves_in_pdf[n - 1 + shift] for n in chosen if 0 <= n - 1 + shift < len(leaves_in_pdf)}
        _assemble(book, all_pages, leaf_of, texts)
        if len(book.pages) >= 0.5 * len(chosen):
            break
    for i, leaf in enumerate(book.leaves):
        (book.oracle if i % 2 == 0 else book.held_out).append(leaf)
    _locate_characters(book)
    return book
