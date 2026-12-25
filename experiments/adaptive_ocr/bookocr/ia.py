"""Internet Archive item access: metadata, character-level hOCR, scandata and page images."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from functools import cache
from typing import TYPE_CHECKING
from urllib.parse import quote

from bookocr import fetch

if TYPE_CHECKING:
    from pathlib import Path


@cache
def metadata(item: str) -> dict:
    return json.loads(fetch.get(f"https://archive.org/metadata/{item}", suffix=".json").read_text())


def _file_named(item: str, ending: str) -> str:
    for f in metadata(item)["files"]:
        if f["name"].endswith(ending):
            return f["name"]
    raise FileNotFoundError(f"{item} has no *{ending}")


def download(item: str, ending: str) -> Path:
    name = _file_named(item, ending)
    return fetch.get(f"https://archive.org/download/{item}/{quote(name)}", suffix=ending)


def chocr_path(item: str) -> Path:
    return download(item, "_chocr.html.gz")


@cache
def access_leaves(item: str) -> list[int] | None:
    """Leaf numbers that appear in the item's PDF, in PDF page order; None if the item has no scandata.

    The hOCR covers every scanned leaf, but the PDF (and so Wikisource's page
    numbering) skips leaves the scanning centre excluded, such as colour cards.
    """
    try:
        root = ET.parse(download(item, "_scandata.xml")).getroot()
    except FileNotFoundError:
        return None
    leaves = []
    for page in root.iter("page"):
        if (page.findtext("addToAccessFormats") or "true").strip().lower() != "false":
            leaves.append(int(page.get("leafNum", "0")))
    return leaves


def page_image(item: str, leaf: int) -> Path:
    """Full-resolution JPEG of one leaf, in the same pixel grid as the hOCR boxes."""
    zip_name = _file_named(item, "_jp2.zip")
    stem = zip_name[: -len(".zip")]
    inner = f"{stem}/{stem[: -len('_jp2')]}_{leaf:04d}.jp2"
    identifier = quote(f"{item}/{zip_name}/{inner}", safe="")
    return fetch.get(f"https://iiif.archive.org/image/iiif/3/{identifier}/full/max/0/default.jpg", suffix=".jpg")
