"""Second-engine baseline: current Tesseract on the same held-out page images.

Usage: python -m bookocr.tesseract [item ...]
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from bookocr import dataset, fetch
from bookocr.align import choose_skipped_lines, page_text, score
from bookocr.hocr import Char, Line, Page, Word
from bookocr.run import RESULTS


def _as_page(text: str) -> Page:
    page = Page(leaf=0, width=1, height=1)
    for line in text.splitlines():
        if words := [Word([Char(ch, 0, 0, 1, 1, 0.0) for ch in token]) for token in line.split()]:
            page.lines.append(Line(words, (0, 0, 1, 1)))
    return page


def recognise(item: str, leaf: int, image: str) -> str:
    path = fetch.CACHE / "tesseract" / item / f"{leaf}.txt"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        out = subprocess.run(
            ["tesseract", image, "stdout", "-l", "eng"], capture_output=True, text=True, check=True, env={"OMP_THREAD_LIMIT": "1", "PATH": "/usr/bin:/bin"}
        )
        path.write_text(out.stdout)
    return path.read_text()


def run_book(entry: dict) -> dict:
    book = dataset.load_book(entry)
    images = book.images()
    with ThreadPoolExecutor(int(os.environ.get("BOOKOCR_WORKERS", "3"))) as pool:
        texts = list(pool.map(lambda leaf: recognise(book.item, leaf, str(images[leaf])), book.held_out))
    totals = [0, 0, 0, 0]
    for leaf, text in zip(book.held_out, texts):
        page = _as_page(text)
        truth = book.truth[leaf]
        s = score(page_text(page, choose_skipped_lines(page, truth)).text, truth)
        totals = [a + b for a, b in zip(totals, (s.char_errors, s.chars, s.word_errors, s.words))]
    version = subprocess.run(["tesseract", "--version"], capture_output=True, text=True, check=True).stdout.splitlines()[0]
    return {"item": book.item, "engine": version, "char_errors": totals[0], "chars": totals[1], "word_errors": totals[2], "words": totals[3]}


if __name__ == "__main__":
    for entry in dataset.manifest():
        if sys.argv[1:] and entry["item"] not in sys.argv[1:]:
            continue
        try:
            result = run_book(entry)
        except Exception as error:  # noqa: BLE001
            print(f"{entry['item']} failed: {error!r}", flush=True)
            continue
        (RESULTS / f"{result['item']}.tesseract.json").write_text(json.dumps(result, indent=2) + "\n")
        print(result["item"], f"CER {result['char_errors'] / max(1, result['chars']):.4f}", flush=True)
