"""Ground truth from English Wikisource's proofread Page: namespace.

Requests are batched hard because Wikimedia throttles unauthenticated
clients on shared addresses to a few requests a minute.
"""

import json
import re

from lxml import html as lxml_html

from bookocr import fetch

API = "https://en.wikisource.org/w/api.php"
VALIDATED = 4
PROOFREAD = 3
_MARK = "@@BOOKOCRPAGE{}@@"
_MARK_RE = re.compile(r"@@BOOKOCRPAGE(\d+)@@")
_BLOCK_TAGS = {"p", "div", "br", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "dd", "dt", "table", "hr", "blockquote"}
_DROP = " | ".join(
    [
        ".//style",
        ".//script",
        ".//sup[contains(@class,'reference')]",
        *(f".//*[contains(@class,'{name}')]" for name in ("mw-cite-backlink", "mw-editsection", "pagenum")),
    ]
)


def _api(params: dict, *, post: bool = False) -> dict:
    params = {**params, "format": "json", "formatversion": "2"}
    path = fetch.get(API, data=params, suffix=".json", serial=True) if post else fetch.get(API, params=params, suffix=".json", serial=True)
    return json.loads(path.read_text())


def page_quality(index_file: str) -> dict[int, int]:
    """Proofreading level of every page in an index: {page number: 0..4}."""
    quality: dict[int, int] = {}
    cont: dict = {}
    while True:
        result = _api(
            {"action": "query", "generator": "allpages", "gapnamespace": "104", "gapprefix": f"{index_file}/", "gaplimit": "500", "prop": "proofread", **cont}
        )
        for page in result.get("query", {}).get("pages", []):
            number = page["title"].rsplit("/", 1)[-1]
            if number.isdigit() and "proofread" in page:
                quality[int(number)] = page["proofread"]["quality"]
        if not (cont := result.get("continue", {})):
            return quality


def html_to_text(fragment: str) -> str:
    root = lxml_html.fromstring(f"<div>{fragment}</div>")
    for el in root.xpath(_DROP):
        el.drop_tree()
    for el in root.iter():
        if el.tag in _BLOCK_TAGS:
            el.tail = "\n" + (el.tail or "")
            if el.tag != "br":
                el.text = "\n" + (el.text or "")
    return root.text_content()


def page_texts(index_file: str, numbers: list[int], batch: int = 40) -> dict[int, str]:
    """Rendered plain text of each page body, footnotes kept on their own page.

    Rendering under a Page: title makes the hyphenated-word templates show the
    printed half of a word split across pages, not the rejoined whole.
    """
    texts: dict[int, str] = {}
    for start in range(0, len(numbers), batch):
        chunk = numbers[start : start + batch]
        wikitext = "".join(f"\n\n{_MARK.format(n)}\n\n{{{{Page:{index_file}/{n}}}}}\n<references/>" for n in chunk)
        result = _api(
            {"action": "parse", "title": f"Page:{index_file}/0", "text": wikitext, "contentmodel": "wikitext", "prop": "text", "disablelimitreport": "1"},
            post=True,
        )
        pieces = _MARK_RE.split(html_to_text(result["parse"]["text"]))
        for number, text in zip(pieces[1::2], pieces[2::2]):
            texts[int(number)] = text
    return texts


def search_indexes(query: str, limit: int = 100) -> list[str]:
    result = _api({"action": "query", "list": "search", "srnamespace": "106", "srsearch": query, "srlimit": str(limit)})
    return [hit["title"].removeprefix("Index:") for hit in result["query"]["search"]]
