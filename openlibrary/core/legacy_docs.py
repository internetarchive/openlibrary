"""Fixes for documents stored in old shapes: /a/, /b/, /l/ and /user/ keys, malformed tables of contents, and a
separate ``title_prefix``. The stored data keeps those shapes, so every reader applies these: Infobase's
``process_json`` hook (openlibrary/plugins/ol_infobase.py), ``MigrationMiddleware``
(openlibrary/plugins/openlibrary/connection.py) and ``infobase_async``.
"""

from typing import Any

_LEGACY_PREFIXES = {"/l/": "/languages/", "/a/": "/authors/", "/b/": "/books/", "/user/": "/people/"}
_TOC_FIELDS = ("level", "label", "title", "pagenum")


def process_key[T](key: T) -> T | str:
    for old, new in _LEGACY_PREFIXES.items():
        if isinstance(key, str) and key.startswith(old):
            return new + key[len(old) :]
    return key


def process_data(data: Any) -> Any:
    """``data`` with every legacy ``"key"`` in it, at any depth, rewritten."""
    if isinstance(data, list):
        return [process_data(d) for d in data]
    elif isinstance(data, dict):
        if "key" in data:
            data["key"] = process_key(data["key"])
        return {k: process_data(v) for k, v in data.items()}
    else:
        return data


def _safeint(value, default=0):
    try:
        return int(value)
    except ValueError, TypeError, OverflowError:
        return default


def fix_table_of_contents(table_of_contents: list) -> list[dict]:
    """Rows as ``{level, label, title, pagenum, ...}`` dicts, from strings, ``{"value": ...}`` and loose dicts; empty
    rows dropped."""

    def row(r):
        extra_fields = {}
        if isinstance(r, str):
            level = 0
            label = ""
            title = str(r)
            pagenum = ""
        elif "value" in r:
            level = 0
            label = ""
            title = str(r["value"])
            pagenum = ""
        elif isinstance(r, dict):
            level = _safeint(r.get("level", "0"), 0)
            label = r.get("label", "")
            title = r.get("title", "")
            pagenum = r.get("pagenum", "")
            # Only the core fields need coercing; anything else a toc_item
            # carries (authors, subtitle, description, ...) passes through.
            extra_fields = {k: v for k, v in r.items() if k not in _TOC_FIELDS}
        else:
            return {}

        return {
            "level": level,
            "label": label,
            "title": title,
            "pagenum": pagenum,
            **extra_fields,
        }

    d = [row(r) for r in table_of_contents]
    return [row for row in d if any(row.get(k) for k in _TOC_FIELDS)]


def fix_doc(doc: dict) -> dict:
    """Drop a work's malformed author entries and fold an edition's ``title_prefix`` into its title."""
    type = doc.get("type", {}).get("key")

    if type == "/type/work":
        if doc.get("authors"):
            doc["authors"] = [a for a in doc["authors"] if "author" in a and "key" in a["author"]]
    elif type == "/type/edition" and "title_prefix" in doc:
        title = doc["title_prefix"].strip() + " " + doc.get("title", "")
        doc["title"] = title.strip()
        del doc["title_prefix"]

    return doc


def normalize(key: str, doc: dict) -> dict:
    """The document stored under ``key`` as Open Library's sync read path returns it."""
    doc = process_data(doc)
    if key.startswith("/books/") and "table_of_contents" in doc:
        doc["table_of_contents"] = fix_table_of_contents(doc["table_of_contents"])
    return fix_doc(doc)
