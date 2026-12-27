"""DOAB (Directory of Open Access Books) parser for the BookWorm feed harvest (#14819).

DOAB (https://doabooks.org) lists peer-reviewed open-access academic books. It
has no OPDS feed, but its DSpace instance serves OAI-PMH at
``https://directory.doabooks.org/oai/request``. This module turns one OAI-PMH
response in the ``xoai`` metadata format into :class:`DoabRecord` objects, and a
record into an Open Library import record.

``xoai`` is the only format DOAB serves that carries everything we need inline:
the licence, the cover image, the full-text link and the publisher's *name*
(``oapen.relation.isPublishedBy`` is a UUID; the name sits under
``linkedItemsMetadata``).

This is the parser only. Nothing imports it yet: the adapter class that fetches
pages and follows ``resumptionToken``, and the ``FEEDS``/``NON_OPDS_ADAPTERS``
entries, come in a follow-up PR. Everything here is pure (bytes in, data out) so
captured responses are the fixtures, and a change to DOAB's xoai layout breaks a
test instead of a harvest silently staging nothing.

The record's id is its DOAB handle, and imports match on it alone (``doab`` in
``add_book.ID_MATCHED_SOURCES``). So the only ISBN emitted is the e-edition's,
which DOAB marks on the cover bitstream: a print ISBN would be wrong on it.

Editors are imported as authors carrying ``role: "Editor"`` (as MARC imports
do). An edited volume with no ``author`` uses its ``editor`` field, which
:data:`EDITORS_AS_AUTHORS` turns off; about a third of DOAB books are
editor-only. Names in the ``author`` field always import, and an editor marker
on them (``"(ed.)"``, ``"Edited by"``) only sets the role, so that policy never
drops a book that has authors.

Every DOAB book is open access, so any record with a download link gets an
open-access acquisition, whatever licence text DOAB gives.

The cover is gated on the coverstore allow-list
(:func:`openlibrary.coverstore.utils.is_allowed_cover_url`), so only a URL
that coverstore would fetch is emitted.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import html
import logging
import re
import unicodedata
import urllib.parse
from typing import TYPE_CHECKING, Any, Final, NamedTuple

import lxml.etree as ET

from openlibrary.bookworm.opds import OPEN_ACCESS_REL
from openlibrary.catalog.utils import get_publication_year, published_in_future_year
from openlibrary.coverstore.utils import is_allowed_cover_url
from openlibrary.utils.isbn import check_digit_10, check_digit_13, normalize_isbn

if TYPE_CHECKING:
    from collections.abc import Iterable

logger = logging.getLogger("openlibrary.bookworm.adapters.doab")

PROVIDER_NAME: Final = "doab"
OAI_NS: Final = "http://www.openarchives.org/OAI/2.0/"
XOAI_NS: Final = "http://www.lyncode.com/xoai"
OAI_ID_PREFIX: Final = "oai:directory.doabooks.org:"
HANDLE_URL: Final = "https://directory.doabooks.org/handle/{handle}"

_DOAB_BITSTREAM_RE: Final = re.compile(
    r"^https://directory\.doabooks\.org/bitstream/(?P<handle>20\.500\.12854/[0-9]+(?:\.[0-9]+)?)/(?P<sequence>[0-9]+)/(?P<name>[^?#/\\\s]+)\Z"
)
"""A thumbnail bitstream URL as DOAB lists it in xoai."""

DROPPED_LANGUAGES: Final = frozenset({"und", "mul", "zxx", "mis"})  # codespell:ignore mis
"""MARC codes that say "no single language"; ``format_languages`` would reject them."""

EDITORS_AS_AUTHORS: bool = True
EDITOR_ROLE: Final = "Editor"

_HANDLE_RE: Final = re.compile(r"^20\.500\.12854/[0-9]+(?:\.[0-9]+)?\Z")
_DOI_PREFIX_RE: Final = re.compile(r"^(?:(?:https?://)?(?:dx\.|www\.)?doi\.org/|doi:\s*)", re.IGNORECASE)
_DOI_RE: Final = re.compile(r"^10\.\d{4,9}/\S+$")
_YEAR_RE: Final = re.compile(r"\b(1[5-9]\d\d|20\d\d)\b", re.ASCII)
# str.isdigit() accepts "²", which int() rejects.
_ASCII_DIGITS_RE: Final = re.compile(r"[0-9]+")
_CLASSIFICATION_CODE_RE: Final = re.compile(r"^[0-9A-Z][0-9A-Z.]*\s+")
# English, German (Hrsg.), French (dir.), Spanish (coord.), Portuguese (org.) and Italian (a cura di) markers, all seen in DOAB.
_EDITOR_SUFFIX_RE: Final = re.compile(r"\s*[(\[](?:eds?\.?(?: lit\.)?|editors?|hrsg\.?|dir\.?|coords?\.?|orgs?\.?|a cura di)[)\]]\s*$", re.IGNORECASE)
# "Doe, J., Roe, R., Poe, P. (eds)": a plural marker on the last name alone names every person in the list.
_PLURAL_EDITOR_SUFFIX_RE: Final = re.compile(r"[(\[](?:eds\.?|editors|coords\.?|orgs\.?)[)\]]\s*$", re.IGNORECASE)
_EDITOR_PREFIX_RE: Final = re.compile(r"^\s*(?:edited by|ed\. by|hrsg\. von|herausgegeben von|sous la direction de|a cura di)(?:\s+|$)", re.IGNORECASE)
_BARE_CODE_RE: Final = re.compile(r"[0-9A-Z.]+")

# Zero-width joiner/non-joiner (U+200C, U+200D) are left alone: Persian, Indic scripts and emoji need them.
_INVISIBLE_RE: Final = re.compile("[\u00ad\u200b\u2060\ufeff]")

_E = f"{{{XOAI_NS}}}element"
_F = f"{{{XOAI_NS}}}field"


class DoabOaiError(Exception):
    """The response is an OAI-PMH ``<error>`` other than ``noRecordsMatch``, or not OAI-PMH at all.

    The adapter lets it propagate so the harvester reports the feed as failed and
    the cursor holds.
    """

    def __init__(self, code: str, message: str = ""):
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code


@dataclasses.dataclass(frozen=True)
class Bitstream:
    """One bitstream of a record's THUMBNAIL bundle: the cover image and its metadata."""

    url: str | None
    format: str | None
    download_url: str | None
    isbn: str | None
    rights: str | None
    rights_uri: str | None


@dataclasses.dataclass(frozen=True)
class DoabRecord:
    """One live DOAB record, source-shaped. Tuples keep source order."""

    handle: str
    titles: tuple[str, ...]
    alternative_titles: tuple[str, ...]
    authors: tuple[str, ...]
    editors: tuple[str, ...]
    dois: tuple[str, ...]
    languages: tuple[str, ...]
    issued: tuple[str, ...]
    publishers: tuple[str, ...]
    places: tuple[str, ...]
    pages: tuple[str, ...]
    abstracts: tuple[str, ...]
    classifications: tuple[str, ...]
    keywords: tuple[str, ...]
    series: tuple[str, ...]
    thumbnails: tuple[Bitstream, ...]
    series_numbers: tuple[str, ...] = ()


class OaiPage(NamedTuple):
    """One parsed OAI-PMH response.

    ``resumption_token`` is None on the last page (DOAB sends an empty
    ``<resumptionToken/>``) and when there is no token at all. DOAB's ``cursor``
    attribute is a page index, not a record offset, so it is deliberately left
    out.
    """

    records: list[DoabRecord]
    deleted: list[str]
    resumption_token: str | None
    complete_list_size: int | None


# --- Parse layer ---


def _parser() -> ET.XMLParser:
    # Network bytes: never resolve entities, load a DTD or touch the network
    # (the house pattern for untrusted XML, as in adapters/bookdash.py).
    return ET.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)


def _collapse(text: str | None) -> str:
    return " ".join((text or "").split())


def _text(value: str) -> str:
    """Display text: HTML entities decoded (``libert&agrave;``), soft hyphens, zero-width spaces and BOMs removed, NFC."""
    return _collapse(unicodedata.normalize("NFC", _INVISIBLE_RE.sub("", html.unescape(value))))


def _texts(values: Iterable[str]) -> tuple[str, ...]:
    return _dedupe(_text(v) for v in values)


def _dedupe(values: Iterable[str]) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for value in values:
        if value and value not in seen:
            seen[value] = None
    return tuple(seen)


def _child(node: ET._Element | None, name: str) -> list[ET._Element]:
    if node is None:
        return []
    return [el for el in node if el.tag == _E and el.get("name") == name]


def _fields(node: ET._Element, name: str) -> list[str]:
    """Direct ``<field name=...>`` children of ``node``, as collapsed text.

    Reads ``.text`` only, never ``itertext()``: with entity resolution off, an
    unexpanded entity would otherwise come back as literal text.
    """
    return [_collapse(el.text) for el in node if el.tag == _F and el.get("name") == name]


def _xoai_values(md: ET._Element, *path: str) -> tuple[str, ...]:
    """Values of a DC-style xoai field, e.g. ``_xoai_values(md, "dc", "title")``.

    The layout is ``element[schema]/element[field]/element[qualifier]?/element[<lang>]/field[@name="value"]``,
    where ``<lang>`` is ``none``, ``*`` or ``en_US`` and one record can mix them.
    Only ``value`` fields that are *direct* children of a ``<lang>`` element are
    read, so a qualifier (``title/alternative``) never leaks into its parent
    (``title``): a qualifier's children are elements, not fields.
    """
    nodes = [md]
    for name in path:
        nodes = [child for node in nodes for child in _child(node, name)]
    values: list[str] = []
    for node in nodes:
        for lang in node:
            if lang.tag == _E:
                values.extend(_fields(lang, "value"))
    return _dedupe(values)


def _publisher_names(md: ET._Element) -> tuple[str, ...]:
    """Publisher names from ``linkedItemsMetadata``; never the bare UUID."""
    names: list[str] = []
    for linked in _child(md, "linkedItemsMetadata"):
        for publisher in _child(linked, "oapen.relation.isPublishedBy"):
            for name_el in _child(publisher, "publisher.name"):
                names.extend(_fields(name_el, "value"))
    return _dedupe(names)


def _thumbnail_bitstreams(md: ET._Element) -> tuple[Bitstream, ...]:
    """Every bitstream in a THUMBNAIL bundle; EXPORT bundles are ignored."""

    def one(bitstream: ET._Element, name: str) -> str | None:
        values = [v for v in _fields(bitstream, name) if v]
        return values[0] if values else None

    found: list[Bitstream] = []
    for bundles in _child(md, "bundles"):
        for bundle in _child(bundles, "bundle"):
            if "THUMBNAIL" not in _fields(bundle, "name"):
                continue
            for bitstreams in _child(bundle, "bitstreams"):
                for bitstream in _child(bitstreams, "bitstream"):
                    found.append(
                        Bitstream(
                            url=one(bitstream, "url"),
                            format=one(bitstream, "format"),
                            download_url=one(bitstream, "oapenidentifierdownloadUrl"),
                            isbn=one(bitstream, "oapenrelationisbn"),
                            rights=_text(one(bitstream, "rights") or "") or None,
                            rights_uri=one(bitstream, "rightsuri"),
                        )
                    )
    return tuple(found)


def _first(bitstreams: Iterable[Bitstream], attr: str) -> str | None:
    """The first non-empty value of ``attr`` across bitstreams (a record can have two)."""
    for bitstream in bitstreams:
        if value := getattr(bitstream, attr):
            return value
    return None


def handle_from_oai_identifier(oai_id: str | None) -> str | None:
    """``oai:directory.doabooks.org:20.500.12854/62823`` -> ``20.500.12854/62823``, else None."""
    oai_id = (oai_id or "").strip()
    if not oai_id.startswith(OAI_ID_PREFIX):
        return None
    handle = oai_id.removeprefix(OAI_ID_PREFIX)
    return handle if _HANDLE_RE.match(handle) else None


def _parse_record(md: ET._Element, handle: str) -> DoabRecord:
    return DoabRecord(
        handle=handle,
        titles=_texts(_xoai_values(md, "dc", "title")),
        alternative_titles=_texts(_xoai_values(md, "dc", "title", "alternative")),
        authors=_texts(_xoai_values(md, "dc", "contributor", "author")),
        editors=_texts(_xoai_values(md, "dc", "contributor", "editor")),
        dois=_xoai_values(md, "oapen", "identifier", "doi"),
        languages=_xoai_values(md, "dc", "language"),
        issued=_xoai_values(md, "dc", "date", "issued"),
        publishers=_texts(_publisher_names(md)),
        places=_texts(_xoai_values(md, "oapen", "place", "publication")),
        pages=_texts(_xoai_values(md, "oapen", "pages")),
        # Many records keep their only abstract, in the book's own language, under otherlanguage.
        abstracts=_texts(_xoai_values(md, "dc", "description", "abstract")) or _texts(_xoai_values(md, "oapen", "abstract", "otherlanguage")),
        classifications=_texts(_xoai_values(md, "dc", "subject", "classification")),
        keywords=_texts(_xoai_values(md, "dc", "subject", "other")),
        series=_texts(_xoai_values(md, "dc", "relation", "ispartofseries")),
        thumbnails=_thumbnail_bitstreams(md),
        series_numbers=_texts(_xoai_values(md, "oapen", "series", "number")),
    )


def parse_oai_page(content: bytes) -> OaiPage:
    """Parse one OAI-PMH ``ListRecords`` or ``GetRecord`` response (``metadataPrefix=xoai``).

    - ``noRecordsMatch`` (DOAB's answer when nothing changed since ``from``) is an
      empty page, not an error.
    - Any other OAI ``<error>``, or a root that isn't OAI-PMH, raises
      :class:`DoabOaiError`.
    - A document with a DTD raises :class:`ValueError`: OAI responses never carry
      one, so it is either broken or hostile.
    - Malformed XML raises :class:`lxml.etree.XMLSyntaxError`.
    - Deleted records go to ``deleted``; a live record whose handle can't be read
      is logged and skipped.
    """
    root = ET.fromstring(content, parser=_parser())
    docinfo = root.getroottree().docinfo
    if docinfo.doctype or docinfo.internalDTD is not None:
        raise ValueError("doab: OAI-PMH response carries a DTD; refusing to parse it")
    if root.tag != f"{{{OAI_NS}}}OAI-PMH":
        raise DoabOaiError("notOaiPmh", f"unexpected root element {root.tag!r}")

    if (error := root.find(f"{{{OAI_NS}}}error")) is not None:
        code = error.get("code") or "unknown"
        if code == "noRecordsMatch":
            return OaiPage([], [], None, 0)
        raise DoabOaiError(code, _collapse(error.text))

    records: list[DoabRecord] = []
    deleted: list[str] = []
    for record in root.iter(f"{{{OAI_NS}}}record"):
        header = record.find(f"{{{OAI_NS}}}header")
        if header is None:
            logger.warning("doab: record without a header; skipping")
            continue
        identifier = header.find(f"{{{OAI_NS}}}identifier")
        handle = handle_from_oai_identifier(identifier.text if identifier is not None else None)
        if header.get("status") == "deleted":
            if handle:
                deleted.append(handle)
            else:
                logger.warning("doab: deleted record with an unreadable identifier %r; ignoring", identifier.text if identifier is not None else None)
            continue
        if not handle:
            logger.warning("doab: record with an unreadable identifier %r; skipping", identifier.text if identifier is not None else None)
            continue
        md = record.find(f"{{{OAI_NS}}}metadata/{{{XOAI_NS}}}metadata")
        if md is None:
            logger.warning("doab: %s has no xoai metadata; skipping", handle)
            continue
        records.append(_parse_record(md, handle))

    token_el = root.find(f".//{{{OAI_NS}}}resumptionToken")
    token = _collapse(token_el.text) if token_el is not None else ""
    size = token_el.get("completeListSize") if token_el is not None else None
    return OaiPage(
        records=records,
        deleted=deleted,
        resumption_token=token or None,
        complete_list_size=int(size) if size and _ASCII_DIGITS_RE.fullmatch(size) else None,
    )


# --- Mapping layer ---


def select_title(record: DoabRecord) -> tuple[str | None, str | None]:
    """``(title, subtitle)``. A subtitle only when there is exactly one alternative title that differs from the title."""
    # A title value with no letter or digit (DOAB has a lone "«") is a broken split, not a title.
    title = next((t for t in record.titles if re.search(r"\w", t)), None)
    subtitle = None
    if len(record.alternative_titles) == 1 and title and record.alternative_titles[0].casefold() != title.casefold():
        subtitle = record.alternative_titles[0]
    return title, subtitle


def select_authors(record: DoabRecord, *, editors_as_authors: bool | None = None) -> list[dict[str, str]]:
    """Authors, or (by policy) the editors of an edited volume, editors with ``role: "Editor"``.

    Names otherwise pass through as DOAB gives them (add_book flips
    ``"Last, First"``); an editor marker on an author name is removed and sets
    the role instead.
    """
    if editors_as_authors is None:
        editors_as_authors = EDITORS_AS_AUTHORS
    if authors := _author_names(record.authors):
        return [{"name": name, "role": EDITOR_ROLE} if is_editor else {"name": name} for name, is_editor in authors]
    if editors_as_authors and (editors := _clean_names(record.editors)):
        return [{"name": name, "role": EDITOR_ROLE} for name in editors]
    return []


def _is_editor_marked(name: str) -> bool:
    return bool(_EDITOR_PREFIX_RE.search(name) or _EDITOR_SUFFIX_RE.search(name))


def _author_names(fields: Iterable[str]) -> list[tuple[str, bool]]:
    """``(name, is_editor)`` for each person in the author fields, de-duplicated like :func:`_clean_names`."""
    people: list[tuple[str, str, bool]] = []  # (raw part, cleaned name, marked)
    for raw in fields:
        parts = split_packed_names(raw)
        # A natural-order list is split after its marker is stripped, so "Edited by A, B, C" marks every part.
        whole_field_marked = _is_editor_marked(raw) and not any(_is_editor_marked(p) for p in parts)
        people.extend((p, name, whole_field_marked or _is_editor_marked(p)) for p in parts if (name := clean_contributor_name(p)))
    if len(people) > 1 and _PLURAL_EDITOR_SUFFIX_RE.search(people[-1][0]) and not any(marked for _, _, marked in people[:-1]):
        people = [(raw, name, True) for raw, name, _ in people]
    merged: dict[str, tuple[str, bool]] = {}
    for _, name, marked in people:
        key = name.casefold()
        first_name, was_marked = merged.get(key, (name, False))
        merged[key] = (first_name, was_marked or marked)
    return list(merged.values())


def _clean_names(names: Iterable[str]) -> list[str]:
    """Cleaned names, de-duplicated case-insensitively: ``"Doe, Jane"`` and ``"Doe, Jane (ed.)"`` are one person."""
    cleaned: dict[str, str] = {}
    for raw in names:
        for part in split_packed_names(raw):
            if (name := clean_contributor_name(part)) and name.casefold() not in cleaned:
                cleaned[name.casefold()] = name
    return list(cleaned.values())


_INVERTED_NAME_RE: Final = re.compile(r"[^,]+, [^,]+")


def split_packed_names(raw: str) -> list[str]:
    """One contributor field as the one or more names it holds.

    Some DOAB fields pack several people, either as glued ``"Last, First"`` pairs
    (``"Breun, PatrickComes, Tina"``) or as a natural-order list
    (``"Valérie Boussard, Delphine Mercier, Pierre Tripier"``). A field is split
    only when every part then looks like one name, so ``"McFadden, James"``, a
    ``"Smith, John, Jr."`` or an organisation with commas is kept whole.
    """
    if raw.count(",") < 2:
        return [raw]
    if glued := _split_glued_names(raw):
        return glued
    parts = clean_contributor_name(raw).split(", ")
    if all(p[:1].isupper() and 2 <= len(p.split()) <= 4 and not any(c.isdigit() for c in p) for p in parts):
        return parts
    logger.warning("doab: contributor %r may hold several names; keeping it whole", raw)
    return [raw]


def _split_glued_names(raw: str) -> list[str] | None:
    # A glued pair starts where a lower-case letter or an editor marker's "]" or ")" runs straight into a capital: "PatrickComes".
    cuts = [i for i in range(1, len(raw)) if raw[i].isupper() and (raw[i - 1].islower() or raw[i - 1] in "])")]
    if not cuts:
        return None
    parts = [raw[start:end].strip() for start, end in zip([0, *cuts], [*cuts, len(raw)], strict=True)]
    # Every part must be one "Last, First"; a cut inside "McFadden" leaves a part with no comma.
    if all(_INVERTED_NAME_RE.fullmatch(clean_contributor_name(p)) for p in parts):
        return parts
    return None


def clean_contributor_name(name: str) -> str:
    """Drop an editor marker: ``"Jane Doe (ed.)"``, ``"[Hrsg.]"`` or ``"Edited by Jane Doe"`` -> ``"Jane Doe"``."""
    return _EDITOR_SUFFIX_RE.sub("", _EDITOR_PREFIX_RE.sub("", name)).strip()


def _valid_isbn(value: str) -> str | None:
    isbn = normalize_isbn(value)
    if not isbn:
        return None
    isbn = isbn.upper()
    try:
        if len(isbn) == 13 and isbn.isdigit() and isbn.startswith(("978", "979")) and check_digit_13(isbn[:12]) == isbn[12]:
            return isbn
        if len(isbn) == 10 and isbn[:9].isdigit() and check_digit_10(isbn[:9]) == isbn[9]:
            return isbn
    except ValueError:
        pass
    return None


def select_isbns(record: DoabRecord) -> tuple[list[str], list[str]]:
    """``(isbn_10, isbn_13)``: the e-edition ISBN DOAB marks on the cover bitstream, if it is valid."""
    if not (raw := _first(record.thumbnails, "isbn")):
        return [], []
    if not (isbn := _valid_isbn(raw)):
        logger.warning("doab: %s has an invalid ISBN %r; dropping it", record.handle, raw)
        return [], []
    return ([], [isbn]) if len(isbn) == 13 else ([isbn], [])


def normalize_doi(value: str) -> str | None:
    """A bare DOI (``10.5772/66585``) from a DOI or DOI URL, or None."""
    doi = _DOI_PREFIX_RE.sub("", (value or "").strip())
    return doi if _DOI_RE.match(doi) else None


def normalize_languages(values: Iterable[str]) -> list[str]:
    """Three-letter MARC codes, lower-cased and de-duplicated, as ``import.schema.json`` requires.

    The "no single language" codes in :data:`DROPPED_LANGUAGES` are dropped.
    No mapping: ``format_languages`` (OL's language table) is the authority at
    import time, as for Book Dash. It rejects the whole record on a code it
    doesn't know, so anything else (``"en"``, ``"English"``) is dropped here.
    """
    codes: list[str] = []
    for value in values:
        code = value.strip().lower()
        if re.fullmatch(r"[a-z]{3}", code) and code not in DROPPED_LANGUAGES and code not in codes:
            codes.append(code)
    return codes


def normalize_publish_date(values: Iterable[str]) -> str | None:
    """The first usable issued date as ``YYYY``, ``YYYY-MM`` or ``YYYY-MM-DD``.

    ``YYYYMMDD`` is reformatted. A date with an impossible month or day keeps
    only its year. Free text falls back to the first plausible year in it.
    """
    for value in values:
        if date := _normalize_one_date(value.strip()):
            return date
    return None


def _normalize_one_date(value: str) -> str | None:
    if match := re.fullmatch(r"(\d{4})(?:-?(\d{2})(?:-?(\d{2}))?)?", value, re.ASCII):
        year, month, day = match.groups()
        if not _YEAR_RE.fullmatch(year):
            return None
        if month is None:
            return year
        # Six bare digits (YYYYMM) are too ambiguous to trust beyond the year.
        if day is None and "-" not in value:
            return year
        try:
            dt.date(int(year), int(month), int(day or 1))
        except ValueError:
            return year
        return f"{year}-{month}" if day is None else f"{year}-{month}-{day}"
    if match := _YEAR_RE.search(value):
        return match.group(1)
    return None


def parse_pages(values: Iterable[str]) -> tuple[int | None, str | None]:
    """``(number_of_pages, pagination)``: a plain count, or the raw text (``"VIII, 166 p."``)."""
    for value in values:
        value = value.strip()
        if not value:
            continue
        if _ASCII_DIGITS_RE.fullmatch(value):
            pages = int(value)
            if 0 < pages < 100000:
                return pages, None
            logger.warning("doab: implausible page count %r; dropping it", value)
            return None, None
        return None, value
    return None, None


def strip_classification_prefix(value: str) -> str | None:
    """The readable leaf of a Thema/BIC path: ``"thema EDItEUR::M ...::MJG Endocrinology"`` -> ``"Endocrinology"``."""
    leaf = value.rsplit("::", maxsplit=1)[-1].strip()
    # A bare code ("LNB", or a code-only leaf) names nothing a reader can use. It is checked before the
    # code prefix is stripped, so an all-caps label after a code ("MJCJ2 AIDS") is kept.
    if _BARE_CODE_RE.fullmatch(leaf):
        return None
    if "::" in value:
        leaf = _CLASSIFICATION_CODE_RE.sub("", leaf)
    return leaf or None


def subjects_from(record: DoabRecord) -> list[str]:
    """Classification leaves, then keywords (split on ``;``), de-duplicated case-insensitively."""
    candidates = [leaf for c in record.classifications if (leaf := strip_classification_prefix(c))]
    candidates += [part.strip() for keyword in record.keywords for part in keyword.split(";")]
    subjects: list[str] = []
    seen: set[str] = set()
    for subject in candidates:
        if subject and subject.casefold() not in seen:
            seen.add(subject.casefold())
            subjects.append(subject)
    return subjects


def doab_cover_url(url: str | None, handle: str) -> str | None:
    """The fetchable URL of one of ``handle``'s own cover images, or None.

    DOAB lists ``/bitstream/<handle>/<sequence>/<name>``, which 301-redirects to
    ``/bitstream/handle/<handle>/<name>?sequence=<sequence>``. That redirect
    decodes an encoded ``?`` in the name (``.png%3f200603``) and then 404s, so
    the direct form is built here. It also saves coverstore one request per
    cover against a host that rate-limits.
    """
    if not url or not (match := _DOAB_BITSTREAM_RE.match(url)) or match["handle"] != handle:
        return None
    cover = f"https://directory.doabooks.org/bitstream/handle/{match['handle']}/{match['name']}?sequence={match['sequence']}"
    # coverstore's allow-list decides which of these it will fetch (images only, no encoded path separators).
    return cover if is_allowed_cover_url(cover) else None


def select_series(record: DoabRecord) -> list[str]:
    """Series names, with the volume number appended as MARC imports do: ``"Physiology -- 27"``.

    The number is added only for exactly one series and one number that has a
    digit in it: some DOAB "numbers" are series codes (``"EBC"``), and a number
    without a series (``"1. Auflage 2021"``) is dropped.
    """
    series = [s for s in record.series if s.casefold() != "none"]
    if len(series) == 1 and len(record.series_numbers) == 1 and re.search(r"[0-9]", record.series_numbers[0]):
        return [f"{series[0]} -- {record.series_numbers[0]}"]
    return series


def select_cover(record: DoabRecord) -> str | None:
    """The first thumbnail that is a cover of this record that coverstore would accept."""
    return next((cover for bitstream in record.thumbnails if (cover := doab_cover_url(bitstream.url, record.handle))), None)


def _web_url(url: str | None) -> str | None:
    """``url`` if it is an http(s) URL with a host, else None.

    A bare ``doi.org/...`` link gets ``https://``, and spaces are percent-encoded
    (IntechOpen's PDF links contain them).
    """
    url = (url or "").strip().replace(" ", "%20")
    if re.match(r"^(?:dx\.)?doi\.org/", url, re.IGNORECASE):
        url = f"https://{url}"
    if not url.lower().startswith(("http://", "https://")) or re.search(r"\s", url):
        return None
    try:
        host = urllib.parse.urlsplit(url).hostname
    except ValueError:
        return None
    return url if host else None


def build_acquisition(record: DoabRecord) -> dict[str, Any] | None:
    """An open-access acquisition for the full text, shaped like ``opds.build_acquisitions``.

    Only when DOAB gives an http(s) download URL. ``data.link`` is required:
    OPDS output skips an acquisition without one.
    """
    for source in record.thumbnails:
        if download_url := _web_url(source.download_url):
            break
    else:
        return None
    # The licence belongs to the file being linked; fall back to the record's other bitstreams only when it has none.
    rights = source.rights or _first(record.thumbnails, "rights")
    rights_uri = source.rights_uri or _first(record.thumbnails, "rights_uri")
    data: dict[str, Any] = {
        "access": "open-access",
        "url": download_url,
        "source_url": HANDLE_URL.format(handle=record.handle),
    }
    if rights:
        data["license"] = rights
    if rights_uri:
        data["license_url"] = rights_uri
    data["link"] = {"href": download_url, "rel": OPEN_ACCESS_REL}
    return {"provider_name": PROVIDER_NAME, "local_id": record.handle, "data": data}


def to_import_record(record: DoabRecord) -> dict[str, Any] | None:
    """Map one DOAB record to an Open Library import record, or None if it can't be imported.

    None when there is no title or no authors (after :func:`select_authors`):
    ``FeedSourcedBook`` requires both, so such a record would stage and then fail
    validation silently. The output is deterministic (source order, no
    timestamps), so mapping the same record twice gives the same dict.
    """
    title, subtitle = select_title(record)
    if not title:
        logger.warning("doab: %s has no title; skipping", record.handle)
        return None
    authors = select_authors(record)
    if not authors:
        logger.warning("doab: %s has no authors or usable editors; skipping", record.handle)
        return None

    identifiers: dict[str, list[str]] = {PROVIDER_NAME: [record.handle]}
    if dois := list(_dedupe(d for raw in record.dois if (d := normalize_doi(raw)))):
        identifiers["doi"] = dois

    out: dict[str, Any] = {
        "title": title,
        "source_records": [f"{PROVIDER_NAME}:{record.handle}"],
        "authors": authors,
        "identifiers": identifiers,
    }
    if subtitle:
        out["subtitle"] = subtitle
    isbn_10, isbn_13 = select_isbns(record)
    if isbn_13:
        out["isbn_13"] = isbn_13
    if isbn_10:
        out["isbn_10"] = isbn_10
    if record.publishers:
        out["publishers"] = list(record.publishers)
    if record.places:
        out["publish_places"] = list(record.places)
    if publish_date := normalize_publish_date(record.issued):
        # add_book rejects the whole record for a future year (forthcoming books); the record is still worth importing.
        if (year := get_publication_year(publish_date)) and published_in_future_year(year):
            logger.warning("doab: %s has a future publish date %r; dropping it", record.handle, publish_date)
        else:
            out["publish_date"] = publish_date
    if languages := normalize_languages(record.languages):
        out["languages"] = languages
    number_of_pages, pagination = parse_pages(record.pages)
    if number_of_pages:
        out["number_of_pages"] = number_of_pages
    if pagination:
        out["pagination"] = pagination
    if record.abstracts:
        out["description"] = record.abstracts[0]
    if subjects := subjects_from(record):
        out["subjects"] = subjects
    if series := select_series(record):
        out["series"] = series
    if cover := select_cover(record):
        out["cover"] = cover
    if acquisition := build_acquisition(record):
        out["acquisitions"] = [acquisition]
    return out
