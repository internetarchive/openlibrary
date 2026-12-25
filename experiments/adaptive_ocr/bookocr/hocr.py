"""Parse the Archive's character-level hOCR (`_chocr.html.gz`) into plain dataclasses."""

from __future__ import annotations

import gzip
import pickle
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from lxml import etree

if TYPE_CHECKING:
    from pathlib import Path

_BBOX = re.compile(r"bbox (-?\d+) (-?\d+) (-?\d+) (-?\d+)")
_CBOX = re.compile(r"x_bboxes (-?\d+) (-?\d+) (-?\d+) (-?\d+)")
_CONF = re.compile(r"x_confs? (-?[\d.]+)")
_XHTML = "{http://www.w3.org/1999/xhtml}"


@dataclass(slots=True)
class Char:
    text: str
    x0: int
    y0: int
    x1: int
    y1: int
    conf: float


@dataclass(slots=True)
class Word:
    chars: list[Char]
    bbox: tuple[int, int, int, int] | None = None
    """The engine's box for the whole word, which can be sound when its character boxes are not."""


@dataclass(slots=True)
class Line:
    words: list[Word]
    bbox: tuple[int, int, int, int]


@dataclass(slots=True)
class Page:
    leaf: int
    width: int
    height: int
    lines: list[Line] = field(default_factory=list)

    def n_chars(self) -> int:
        return sum(len(w.chars) for line in self.lines for w in line.words)


def _klass(el) -> str:
    return el.get("class") or ""


def _box(pattern: re.Pattern, title: str) -> tuple[int, int, int, int] | None:
    if found := pattern.search(title):
        x0, y0, x1, y1 = map(int, found.groups())
        return x0, y0, x1, y1
    return None


def _parse_page(el, leaf: int) -> Page:
    _, _, width, height = _box(_BBOX, el.get("title") or "") or (0, 0, 1, 1)
    page = Page(leaf=leaf, width=width, height=height)
    for line_el in el.iter(f"{_XHTML}span"):
        if not _klass(line_el).startswith("ocr_line") and _klass(line_el) not in ("ocr_caption", "ocr_header", "ocr_textfloat"):
            continue
        words = []
        for word_el in line_el.iter(f"{_XHTML}span"):
            if _klass(word_el) != "ocrx_word":
                continue
            chars = []
            for c in word_el.iter(f"{_XHTML}span"):
                if _klass(c) != "ocrx_cinfo" or not (c.text and c.text.strip()):
                    continue
                title = c.get("title") or ""
                if not (box := _CBOX.search(title)):
                    continue
                cx0, cy0, cx1, cy1 = map(int, box.groups())
                if cx1 <= cx0 or cy1 <= cy0:
                    continue
                conf = _CONF.search(title)
                chars.append(Char(c.text.strip(), cx0, cy0, cx1, cy1, float(conf.group(1)) if conf else 0.0))
            if chars:
                words.append(Word(chars, _box(_BBOX, word_el.get("title") or "")))
        if words:
            words.sort(key=lambda w: w.bbox[0] if w.bbox else w.chars[0].x0)
            page.lines.append(Line(words, _box(_BBOX, line_el.get("title") or "") or (0, 0, 0, 0)))
    return page


def load_pages(chocr_gz: Path) -> dict[int, Page]:
    """All pages of a chOCR file keyed by leaf number, cached beside the download."""
    cached = chocr_gz.with_suffix(".words.pkl")
    if cached.exists():
        return pickle.loads(cached.read_bytes())
    pages: dict[int, Page] = {}
    with gzip.open(chocr_gz, "rb") as stream:
        leaf = 0
        for _, el in etree.iterparse(stream, events=("end",), tag=f"{_XHTML}div", recover=True, huge_tree=True):
            if _klass(el) != "ocr_page":
                continue
            pages[leaf] = _parse_page(el, leaf)
            leaf += 1
            el.clear()
            while el.getprevious() is not None:
                del el.getparent()[0]
    cached.write_bytes(pickle.dumps(pages))
    return pages
