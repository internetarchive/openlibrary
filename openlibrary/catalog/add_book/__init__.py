"""Module to load books into Open Library.

This is used to load books from various MARC sources, including
Internet Archive.

For loading a book, the available metadata is compiled as a dict,
called a record internally. Here is a sample record:

    {
        "title": "The Adventures of Tom Sawyer",
        "source_records": ["ia:TheAdventuresOfTomSawyer_201303"],
        "authors": [{
            "name": "Mark Twain"
        }]
    }

The title and source_records fields are mandatory.

A record is loaded by calling the load function.

    record = {...}
    response = load(record)

"""

import itertools
import logging
import re
import uuid
from collections import defaultdict
from collections.abc import Iterable, Iterator
from html import unescape as html_unescape
from time import sleep
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import urlparse

import requests
import web

from infogami import config
from openlibrary import accounts
from openlibrary.catalog.add_book.load_book import (
    author_import_record_to_author,
    import_record_to_edition,
)
from openlibrary.catalog.add_book.match import editions_match, mk_norm
from openlibrary.catalog.utils import (
    EARLIEST_PUBLISH_YEAR_FOR_BOOKSELLERS,
    InvalidLanguage,
    format_languages,
    get_non_isbn_asin,
    get_publication_year,
    is_independently_published,
    is_promise_item,
    needs_isbn_and_lacks_one,
    publication_too_old_and_not_exempt,
    published_in_future_year,
)
from openlibrary.core import lending
from openlibrary.plugins.upstream.utils import safeget, setup_requests, strip_accents
from openlibrary.utils import dicthash, extract_numeric_id_from_olid, server_timing, uniq
from openlibrary.utils.isbn import normalize_isbn
from openlibrary.utils.lccn import normalize_lccn
from openlibrary.utils.oclc import normalize_oclc
from openlibrary.utils.request_context import site

if TYPE_CHECKING:
    from openlibrary.plugins.upstream.models import Edition

logger = logging.getLogger("add_book")

re_normalize = re.compile("[^[:alphanum:] ]", re.UNICODE)
re_lang = re.compile("^/languages/([a-z]{3})$")
ISBD_UNIT_PUNCT = " : "  # ISBD cataloging title-unit separator punctuation
# Infobase caps a `things()` limit at 1000; see `author_work_keys`.
WORKS_QUERY_PAGE_SIZE: Final = 1000
SUSPECT_PUBLICATION_DATES: Final = [
    "1900",
    "January 1, 1900",
    "1900-01-01",
    "????",
    "01-01-1900",
]
SUSPECT_DATE_EXEMPT_SOURCES: Final = ["wikisource"]
SUSPECT_AUTHOR_NAMES: Final = ["unknown", "n/a"]
SOURCE_RECORDS_REQUIRING_DATE_SCRUTINY: Final = ["amazon", "bwb", "promise"]
# source_records prefix -> identifiers key. These sources' records are
# separate e-editions identified by the source's own id, so an import from one
# only ever matches an edition carrying that same id; matching on title would
# merge it into some other edition of the work, or miss and duplicate it.
ID_MATCHED_SOURCES: Final = {
    "doab": "doab",
    "project_gutenberg": "project_gutenberg",
    "standard_ebooks": "standard_ebooks",
    "wikisource": "wikisource",
}
ALLOWED_COVER_HOSTS: Final = (
    "archive.org",
    "books.google.com",
    "cdn.sanity.io",
    "commons.wikimedia.org",
    "covers.openlibrary.org",
    "m.media-amazon.com",
    "www.gutenberg.org",
)


# Matches decimal (&#1059;) and hex (&#x41B;) HTML numeric character references only.
# Named entities like &amp; are intentionally excluded to avoid false positives in
# titles that legitimately contain "&" (e.g. "Tom & Jerry").
_HTML_NUMERIC_ENTITY_RE = re.compile(r"&#(?:[0-9]{1,6}|x[0-9a-fA-F]{1,6});")


def _unescape_html_entities(s: str) -> str:
    """Unescape HTML entities in s, but only when a numeric/hex entity is present.

    The guard (_HTML_NUMERIC_ENTITY_RE) fires on decimal (&#1059;) and hex
    (&#x41B;) entities only — bare & and named entities (&amp;) do not trigger
    it, so strings with only those pass through unchanged.  However, once the
    guard fires, html.unescape() decodes ALL entities in the string, including
    any named ones that happen to be present alongside the numeric ones.
    Example: '&#1059; &amp; bar' -> '\\u0423 & bar'.
    """
    return html_unescape(s) if _HTML_NUMERIC_ENTITY_RE.search(s) else s


type_map = {
    "description": "text",
    "notes": "text",
    "number_of_pages": "int",
}


class CoverNotSaved(Exception):
    def __init__(self, f):
        self.f = f

    def __str__(self):
        return f"coverstore responded with: '{self.f}'"


class RequiredFields(Exception):
    def __init__(self, fields: Iterable[str]):
        self.fields = fields

    def __str__(self):
        return f"missing required field(s): {self.fields}"


class PublicationYearTooOld(Exception):
    def __init__(self, year):
        self.year = year

    def __str__(self):
        return f"publication year is too old (i.e. earlier than {EARLIEST_PUBLISH_YEAR_FOR_BOOKSELLERS}): {self.year}"


class PublishedInFutureYear(Exception):
    def __init__(self, year):
        self.year = year

    def __str__(self):
        return f"published in future year: {self.year}"


class IndependentlyPublished(Exception):
    def __init__(self):
        pass

    def __str__(self):
        return "book is independently published"


class SourceNeedsISBN(Exception):
    def __init__(self):
        pass

    def __str__(self):
        return "this source needs an ISBN"


subject_fields = ["subjects", "subject_places", "subject_times", "subject_people"]


def normalize(s: str) -> str:
    """Strip non-alphanums and truncate at 25 chars."""
    norm = strip_accents(s).lower()
    norm = norm.replace(" and ", " ")
    if norm.startswith("the "):
        norm = norm[4:]
    elif norm.startswith("a "):
        norm = norm[2:]
    # strip bracketed text
    norm = re.sub(r" ?\(.*\)", "", norm)
    return norm.replace(" ", "")[:25]


def is_redirect(thing):
    """
    :param Thing thing:
    :rtype: bool
    """
    if not thing:
        return False
    return thing.type.key == "/type/redirect"


def split_subtitle(full_title: str):
    """
    Splits a title into (title, subtitle),
    strips parenthetical tags. Used for bookseller
    catalogs which do not pre-separate subtitles.

    :param str full_title:
    :rtype: (str, str | None)
    :return: (title, subtitle | None)
    """

    # strip parenthetical blocks wherever they occur
    # can handle 1 level of nesting
    re_parens_strip = re.compile(r"\(([^\)\(]*|[^\(]*\([^\)]*\)[^\)]*)\)")
    clean_title = re.sub(re_parens_strip, "", full_title)

    titles = clean_title.split(":")
    subtitle = titles.pop().strip() if len(titles) > 1 else None
    title = ISBD_UNIT_PUNCT.join([unit.strip() for unit in titles])
    return (title, subtitle)


def author_work_keys(author_key: str) -> Iterator[list[str]]:
    """
    Yields pages of work keys for the given author.

    The `limit` has to be passed explicitly: Infobase defaults a `things()` query
    that doesn't carry one to 20 results, and caps an explicit one at
    WORKS_QUERY_PAGE_SIZE (both in `infobase/readquery.py`). Authors with more
    works than that are paged through with `offset`.

    The query is sorted by key so the pages are stable: without a sort, Infobase
    runs the select with no ORDER BY, and paging with `offset` could skip or repeat
    works for an author with more than one page of them.

    :param str author_key: an author key, "/authors/OL..A"
    """
    offset = 0
    while True:
        page = list(
            site.get().things(
                {
                    "type": "/type/work",
                    "authors": {"author": {"key": author_key}},
                    "sort": "key",
                    "limit": WORKS_QUERY_PAGE_SIZE,
                    "offset": offset,
                }
            )
        )
        if page:
            yield page
        if len(page) < WORKS_QUERY_PAGE_SIZE:
            return
        offset += WORKS_QUERY_PAGE_SIZE


def find_matching_work(e):
    """
    Looks for an existing Work representing the new import edition.

    First tries to match by work_identifiers (external IDs such as Goodreads
    work ID or Wikidata Q-number) if any are present in the record.  Identifier
    matches take priority over title matching: a caller that supplies a work
    identifier is asserting they already know which Work this is.

    Falls back to comparing normalized titles for every work by each author,
    which is the original behaviour.

    :param dict e: An OL edition suitable for saving, has a key, and has full Authors with keys
                   but has not yet been saved.
    :rtype: None or str
    :return: the matched work key "/works/OL..W" if found
    """
    # --- identifier-based match (priority) ---
    for identifier, vals in e.get("work_identifiers", {}).items():
        for val in vals:
            q = {"type": "/type/work", f"identifiers.{identifier}": val}
            matches = list(site.get().things(q))
            if matches:
                return matches[0]

    # --- title-based match (fallback) ---
    seen = set()
    for a in e["authors"]:
        for work_keys in author_work_keys(a["key"]):
            works = {w.key: w for w in site.get().get_many(work_keys)}
            for wkey in work_keys:
                w = works.get(wkey)
                if w is None or wkey in seen:
                    continue
                seen.add(wkey)
                if not w.get("title"):
                    continue
                if mk_norm(w["title"]) == mk_norm(e["title"]):
                    assert w.type.key == "/type/work"
                    return wkey


def load_author_import_records(authors_in, edits, source, save: bool = True):
    """
    Steps through an import record's authors, and creates new records if new,
    adding them to 'edits' to be saved later.

    :param list authors_in: import author dicts [{"name:" "Bob"}, ...], maybe dates
    :param list edits: list of Things to be saved later. Is modified by this method.
    :param str source: Source record e.g. marc:marc_ex/part01.dat:26456929:680
    :rtype: tuple
    :return: (list, list) authors [{"key": "/author/OL..A"}, ...], author_reply
    """
    authors = []
    author_reply = []
    for a in authors_in:
        new_author = "key" not in a
        if new_author:
            status = "created"
            if save:
                a["key"] = site.get().new_key("/type/author")
            else:
                a["key"] = f"/authors/__new__{uuid.uuid4()}"
            a["source_records"] = [source]
        else:
            stored = site.get().get(a["key"])  # Fresh read to check for modifications
            status = "modified" if a.dict() != stored.dict() else "matched"
        if status == "created":
            edits.append(a)
        elif status == "modified":
            edits.append(a.dict())
        authors.append({"key": a["key"]})
        author_reply.append(
            {
                "key": a["key"],
                "name": a["name"],
                "status": status,
            }
        )
    return (authors, author_reply)


def new_work(edition: dict, rec: dict, cover_id: int | None = None, save: bool = True) -> dict:
    """
    :param edition: New OL Edition
    :param rec: Edition import data
    :return: a work to save
    """
    w = {
        "type": {"key": "/type/work"},
        "title": rec["title"],
    }
    for s in subject_fields:
        if s in rec:
            w[s] = rec[s]

    if "authors" in edition:
        w["authors"] = []
        assert len(edition["authors"]) == len(rec["authors"]), "Author import failed!"
        for i, akey in enumerate(edition["authors"]):
            author = {"type": {"key": "/type/author_role"}, "author": akey}
            if role := rec["authors"][i].get("role"):
                author["role"] = role
            w["authors"].append(author)

    if "description" in rec:
        w["description"] = {"type": "/type/text", "value": rec["description"]}

    if save:
        w["key"] = site.get().new_key("/type/work")
    else:
        w["key"] = f"/works/__new__{uuid.uuid4()}"

    if edition.get("covers"):
        w["covers"] = edition["covers"]

    return w


def add_cover(cover_url, ekey, account_key=None):
    """
    Adds a cover to coverstore and returns the cover id.

    :param str cover_url: URL of cover image
    :param str ekey: Edition key /book/OL..M
    :rtype: int or None
    :return: Cover id, or None if upload did not succeed
    """
    olid = ekey.split("/")[-1]
    coverstore_url = config.get("coverstore_url").rstrip("/")
    upload_url = coverstore_url + "/b/upload2"
    if upload_url.startswith("//"):
        upload_url = "{}:{}".format(web.ctx.get("protocol", "http"), upload_url)
    if not account_key:
        user = accounts.get_current_user()
        if not user:
            raise RuntimeError("accounts.get_current_user() failed")
        account_key = user.get("key") or user.get("_key")
    params = {
        "author": account_key,
        "data": None,
        "source_url": cover_url,
        "olid": olid,
        "ip": web.ctx.ip,
    }
    reply = None
    for _ in range(10):
        try:
            with server_timing.timed("coverstore-upload") as call:
                response = requests.post(upload_url, data=params)
                call.failed = response.status_code >= 500
        except requests.HTTPError:
            sleep(2)
            continue
        body = response.text
        if response.status_code == 500:
            raise CoverNotSaved(body)
        if body not in ["", "None"]:
            reply = response.json()
            if response.status_code == 200 and "id" in reply:
                break
        sleep(2)
    if not reply or reply.get("message") == "Invalid URL":
        return
    cover_id = int(reply["id"])
    return cover_id


def get_ia_item(ocaid):
    import internetarchive as ia

    cfg = {"general": {"secure": False}}
    with server_timing.timed("ia-item"):
        item = ia.get_item(ocaid, config=cfg)
    return item


def modify_ia_item(item, data):
    access_key = lending.config_ia_ol_metadata_write_s3 and lending.config_ia_ol_metadata_write_s3["s3_key"]
    secret_key = lending.config_ia_ol_metadata_write_s3 and lending.config_ia_ol_metadata_write_s3["s3_secret"]
    with server_timing.timed("ia-modify-metadata") as call:
        response = item.modify_metadata(data, access_key=access_key, secret_key=secret_key)
        call.failed = response.status_code >= 500
    return response


def update_ia_metadata_for_ol_edition(edition_id):
    """
    Writes the Open Library Edition and Work id to a linked
    archive.org item.

    :param str edition_id: of the form OL..M
    :rtype: dict
    :return: error report, or modified archive.org metadata on success
    """

    data = {"error": "No qualifying edition"}
    if edition_id:
        ed = site.get().get(f"/books/{edition_id}")
        if ed.ocaid:
            work = ed.works[0] if ed.get("works") else None
            if work and work.key:
                item = get_ia_item(ed.ocaid)
                work_id = work.key.split("/")[2]
                r = modify_ia_item(
                    item,
                    {"openlibrary_work": work_id, "openlibrary_edition": edition_id},
                )
                if r.status_code != 200:
                    data = {"error": f"{item.identifier} failed: {r.content}"}
                else:
                    data = item.metadata
    return data


def normalize_record_bibids(rec: dict):
    """
    Returns the Edition import record with ISBNs, LCCNs, and OCLC numbers cleaned.

    :param dict rec: Edition import record
    :rtype: dict
    :return: A record with cleaned ISBN, LCCN, and OCLC fields.
    """
    for field in ("isbn_13", "isbn_10", "isbn"):
        if rec.get(field):
            rec[field] = [normalize_isbn(isbn) for isbn in rec.get(field, "") if normalize_isbn(isbn)]
    if rec.get("lccn"):
        rec["lccn"] = [normalize_lccn(lccn) for lccn in rec.get("lccn", "") if normalize_lccn(lccn)]
    if oclc_numbers := rec.get("oclc_numbers"):
        if isinstance(oclc_numbers, str):
            oclc_numbers = [oclc_numbers]
        rec["oclc_numbers"] = list(dict.fromkeys(number for value in oclc_numbers if value is not None and (number := normalize_oclc(str(value)))))
    return rec


def isbns_from_record(rec: dict) -> list[str]:
    """
    Returns a list of all isbns from the various possible isbn fields.

    :param dict rec: Edition import record
    :rtype: list
    """
    isbns = rec.get("isbn", []) + rec.get("isbn_10", []) + rec.get("isbn_13", [])
    return isbns


def find_id_matched_source(rec: dict) -> tuple[str, str] | None:
    """The ``(identifiers key, id)`` of a source whose imports match on id alone.

    E.g. ``project_gutenberg:1661`` -> ``("project_gutenberg", "1661")``.
    """
    for src in rec.get("source_records") or []:
        prefix, _, source_id = src.partition(":")
        if source_id and (key := ID_MATCHED_SOURCES.get(prefix)):
            return key, source_id
    return None


def find_ol_edition_ref(rec: dict) -> str | None:
    """The ``/books/OL...M`` key an import record names outright, if any.

    Some sources know exactly which edition they are describing -- a provider
    feed whose own local id IS the Open Library edition number, for instance --
    and pass it as ``openlibrary``. For those records the edition is not a thing
    to be inferred from the bibliographic data; it is given.
    """
    if ol_id := rec.get("openlibrary"):
        return f"/books/{ol_id}"
    return None


def resolve_edition_ref(ol_key: str) -> str | None:
    """The live edition an ``/books/OL...M`` reference resolves to, or None.

    A named id is only as good as whoever typed it. Lenny, for example, accepts
    the Open Library edition number as an unvalidated form field
    (ArchiveLabs/lenny#214), so a typo'd, deleted or simply wrong id arrives
    looking exactly like a good one -- and ``_load`` would then dereference the
    key unconditionally. Redirects are followed; anything that does not resolve
    to a live edition returns None, so a caller can fall back to ordinary
    matching instead of saving against a key that is not there.
    """
    thing = site.get().get(ol_key)
    if is_redirect(thing) and (location := getattr(thing, "location", None)):
        thing = site.get().get(location)
    if not thing or thing.type.key != "/type/edition":
        return None
    return thing.key


def build_pool(rec: dict) -> dict[str, list[str]]:
    """
    Searches for existing edition matches on title and bibliographic keys.

    :param dict rec: Edition record
    :rtype: dict
    :return: {<identifier: title | isbn | lccn etc>: [list of /books/OL..M keys that match rec on <identifier>]}
    """
    pool = defaultdict(set)
    match_fields = ("title", "oclc_numbers", "lccn", "ocaid")

    if ol_key := find_ol_edition_ref(rec):
        if verified := resolve_edition_ref(ol_key):
            # The record names its edition and that edition exists: this IS the
            # answer, not a candidate to weigh against title evidence. Narrow the
            # pool to it, the same way an ID_MATCHED_SOURCES id narrows to itself.
            #
            # Deliberately checked BEFORE the title pool rather than relying on
            # find_quick_match, which only runs when build_pool returned
            # something. A record with no same-title match in the catalog -- an
            # obscure local-history pamphlet, exactly the material a
            # library-in-a-box feed carries -- would otherwise skip the shortcut
            # and create a duplicate of the edition it just named. The id should
            # win most decisively where there is nothing else to go on.
            return {"openlibrary": [verified]}
        # A dangling id is a data-entry error at the source, not a reason to skip
        # matching altogether: fall through to the ordinary pool.
        #
        # Names the source record, because trust in a provider's ids is decided
        # per provider, not per record: a handful of these is data entry, a
        # large or growing share means that provider's ids are not trustworthy
        # and its feed should be deactivated. Aggregating this line by source
        # prefix is how that becomes visible.
        source = (rec.get("source_records") or ["?"])[0]
        logger.warning(
            "import record %s names %s, which does not resolve to an edition; matching normally",
            source,
            ol_key,
        )

    if id_source := find_id_matched_source(rec):
        id_key, source_id = id_source
        if ekeys := editions_matched(rec, f"identifiers.{id_key}", source_id):
            return {id_key: ekeys}
        return {}

    # Find records with matching fields
    for field in match_fields:
        pool[field] = set(editions_matched(rec, field))

    # update title pool with normalized title matches
    pool["title"].update(set(editions_matched(rec, "normalized_title_", normalize(rec["title"]))))

    # Find records with matching ISBNs
    if isbns := isbns_from_record(rec):
        pool["isbn"] = set(editions_matched(rec, "isbn_", isbns))
    return {k: list(v) for k, v in pool.items() if v}


def find_quick_match(rec: dict) -> str | None:
    """
    Attempts to quickly find an existing item match using bibliographic keys.

    :param dict rec: Edition record
    :return: First key matched of format "/books/OL..M" or None if no match found.
    """
    if (ol_key := find_ol_edition_ref(rec)) and (verified := resolve_edition_ref(ol_key)):
        # The record names its edition and that edition exists: that is the
        # answer. A named id that does NOT resolve deliberately falls through to
        # the checks below rather than returning a key _load() would dereference
        # and raise on.
        return verified

    if id_source := find_id_matched_source(rec):
        id_key, source_id = id_source
        ekeys = editions_matched(rec, f"identifiers.{id_key}", source_id)
        return ekeys[0] if ekeys else None

    ekeys = editions_matched(rec, "ocaid")
    if ekeys:
        return ekeys[0]

    if isbns := isbns_from_record(rec):
        ekeys = editions_matched(rec, "isbn_", isbns)
        if ekeys:
            return ekeys[0]

    # Look for a matching non-ISBN ASIN identifier (e.g. from a BWB promise item).
    if (non_isbn_asin := get_non_isbn_asin(rec)) and (ekeys := editions_matched(rec, "identifiers.amazon", non_isbn_asin)):
        return ekeys[0]

    # Only searches for the first value from these lists
    for f in "source_records", "oclc_numbers", "lccn":
        if rec.get(f):
            if f == "source_records" and not rec[f][0].startswith("ia:"):
                continue
            if ekeys := editions_matched(rec, f, rec[f][0]):
                return ekeys[0]
    return None


def editions_matched(rec: dict, key: str, value=None) -> list[str]:
    """
    Search OL for editions matching record's 'key' value.

    :param dict rec: Edition import record
    :param str key: Key to search on, e.g. 'isbn_'
    :param list|str value: Value or Values to use, overriding record values
    :rtype: list
    :return: List of edition keys ["/books/OL..M",]
    """
    if value is None and key not in rec:
        return []

    if value is None:
        value = rec[key]

    q = {"type": "/type/edition", key: value}

    ekeys = list(site.get().things(q))
    return ekeys


def find_threshold_match(rec: dict, edition_pool: dict[str, list[str]]) -> str | None:
    """
    Find the best match for rec in edition_pool and return its key.
    :param dict rec: the new edition we are trying to match.
    :param dict edition_pool: edition key matches, output of build_pool(import record)
    :return: None or the edition key '/books/OL...M' of the best edition match for enriched_rec in edition_pool
    """
    seen = set()
    for edition_keys in edition_pool.values():
        for edition_key in edition_keys:
            if edition_key in seen:
                continue
            thing = None
            while not thing or is_redirect(thing):
                seen.add(edition_key)
                thing = site.get().get(edition_key)
                if thing is None:
                    break
                if is_redirect(thing):
                    edition_key = thing["location"]
            if thing and editions_match(rec, thing):
                return edition_key
    return None


def check_cover_url_host(cover_url: str | None, allowed_cover_hosts: Iterable[str] = ALLOWED_COVER_HOSTS) -> bool:
    if not cover_url:
        return False

    parsed_url = urlparse(url=cover_url)

    host_is_allowed = parsed_url.netloc.casefold() in (host.casefold() for host in allowed_cover_hosts)

    if not host_is_allowed:
        logger.warning(
            "disallowed cover host",
            extra={"host": parsed_url.netloc.casefold(), "url": cover_url},
        )
        return False

    return True


def load_data(  # noqa: PLR0912, PLR0915
    rec: dict,
    account_key: str | None = None,
    existing_edition: Edition | None = None,
    save: bool = True,
):
    """
    Adds a new Edition to Open Library, or overwrites existing_edition with rec data.

    The overwrite option exists for cases where the existing edition data
    should be (nearly) completely overwritten by rec data. Revision 1 promise
    items are an example.

    Checks for existing Works.
    Creates a new Work, and Author, if required,
    otherwise associates the new Edition with the existing Work.

    :param dict rec: Edition record to add (no further checks at this point)
    :rtype: dict
    :return:
        {
            "success": False,
            "error": <error msg>
        }
      OR
        {
            "success": True,
            "work": {"key": <key>, "status": "created" | "modified" | "matched"},
            "edition": {"key": <key>, "status": "created"},
            "authors": [{"status": "matched", "name": "John Smith", "key": <key>}, ...]
        }
    """

    try:
        # get an OL style edition dict
        rec_as_edition = import_record_to_edition(rec)
        edition: dict[str, Any]
        if existing_edition:
            # Note: This will overwrite any fields in the existing edition. This is ok for
            # now, because we'll really only come here when overwriting a promise
            # item
            edition = existing_edition.dict() | rec_as_edition

            # Preserve source_records to avoid data loss.
            edition["source_records"] = existing_edition.get("source_records", []) + rec.get("source_records", [])

            # Preserve existing authors, if any.
            if authors := existing_edition.get("authors"):
                edition["authors"] = authors

        else:
            edition = rec_as_edition

    except InvalidLanguage as e:
        return {
            "success": False,
            "error": str(e),
        }

    edition_key = edition.get("key")
    if not edition_key:
        if save:
            edition_key = site.get().new_key("/type/edition")
        else:
            edition_key = f"/books/__new__{uuid.uuid4()}"

    cover_url = edition.pop("cover", None)
    if not check_cover_url_host(cover_url):
        cover_url = None

    cover_id = None
    if cover_url:
        if save:
            cover_id = add_cover(cover_url, edition_key, account_key=account_key)
        else:
            # Something to indicate that it will exist if we're just previewing.
            # Must be a number for downstream code to work
            cover_id = -2

    if cover_id:
        edition["covers"] = [cover_id]

    edits: list[dict] = []  # Things (Edition, Work, Authors) to be saved
    reply: dict = {}
    if not save:
        reply["preview"] = True
        reply["edits"] = edits

    authors_in = edition.get("authors", [])
    authors, author_reply = load_author_import_records(authors_in, edits, rec["source_records"][0], save=save)

    if authors:
        edition["authors"] = authors
        reply["authors"] = author_reply

    work_key = safeget(lambda: edition["works"][0]["key"])
    work_state = "created"
    # Look for an existing work
    if not work_key and "authors" in edition:
        work_key = find_matching_work(edition)
    if work_key:
        work = site.get().get(work_key)
        work_state = "matched"
        need_update = False
        for k in subject_fields:
            if k not in rec:
                continue
            for s in rec[k]:
                if normalize(s) not in [normalize(existing) for existing in work.get(k, [])]:
                    work.setdefault(k, []).append(s)
                    need_update = True
        if cover_id:
            work.setdefault("covers", []).append(cover_id)
            need_update = True
        if "work_identifiers" in rec:
            existing_raw = work.get("identifiers") or {}
            # work is a Thing object; .dict() normalizes it to a plain dict for comparison
            existing = existing_raw.dict() if hasattr(existing_raw, "dict") else dict(existing_raw)
            # Only enrich if this work was matched via one of the rec's identifiers.
            # Title-based fallback matches don't confirm the work_identifiers apply here.
            if any(v in (existing.get(k) or []) for k, vals in rec["work_identifiers"].items() for v in vals):
                # Deep-copy lists to avoid aliasing existing[k] through the defaultdict
                identifiers = defaultdict(list, {k: list(v) for k, v in existing.items()})
                for k, vals in rec["work_identifiers"].items():
                    identifiers[k].extend(vals)
                    identifiers[k] = list(set(identifiers[k]))
                new_ids = dict(identifiers)
                if existing != new_ids:
                    work["identifiers"] = new_ids
                    need_update = True
        if need_update:
            work_state = "modified"
            edits.append(work.dict())
    else:
        # Create new work
        work = new_work(edition, rec, cover_id, save=save)
        work_state = "created"
        work_key = work["key"]
        edits.append(work)

    assert work_key
    if not edition.get("works"):
        edition["works"] = [{"key": work_key}]
    edition["key"] = edition_key
    edits.append(edition)

    if save:
        comment = "overwrite existing edition" if existing_edition else "import new book"
        action = "edit-book" if existing_edition else "add-book"
        site.get().save_many(edits, comment=comment, action=action)

        # Writes back `openlibrary_edition` and `openlibrary_work` to
        # archive.org item after successful import:
        if "ocaid" in rec:
            update_ia_metadata_for_ol_edition(edition_key.split("/")[-1])

    reply["success"] = True
    reply["edition"] = {"key": edition_key, "status": "modified"} if existing_edition else {"key": edition_key, "status": "created"}
    reply["work"] = {"key": work_key, "status": work_state}
    return reply


def normalize_import_record(rec: dict) -> None:
    """
    Normalize the import record by:
        - Verifying required fields;
        - Ensuring source_records is a list;
        - Splitting subtitles out of the title field;
        - Cleaning all ISBN and LCCN fields ('bibids');
        - Deduplicate authors; and
        - Remove throw-away data used for validation.
        - Remove publication years of 1900 for AMZ/BWB/Promise.

        NOTE: This function modifies the passed-in rec in place.
    """
    required_fields = {
        "title",
        "source_records",
    }  # ['authors', 'publishers', 'publish_date']
    if missing_required_fields := required_fields - rec.keys():
        raise RequiredFields(missing_required_fields)

    # Ensure source_records is a list.
    if not isinstance(rec["source_records"], list):
        rec["source_records"] = [rec["source_records"]]

    publication_year = get_publication_year(rec.get("publish_date"))
    if publication_year and published_in_future_year(publication_year):
        del rec["publish_date"]

    # Unescape HTML numeric/hex character references introduced by some import
    # sources (e.g. BetterWorldBooks).  Must run before subtitle split so that
    # a colon buried inside an entity sequence doesn't produce a spurious split.
    _EDITION_TEXT_FIELDS = (
        "title",
        "subtitle",
        "full_title",
        "by_statement",
        "edition_name",
        "description",
        "pagination",
        "first_sentence",
        "notes",
        "copyright_date",
    )
    for field in _EDITION_TEXT_FIELDS:
        value = rec.get(field)
        if isinstance(value, str):
            rec[field] = _unescape_html_entities(value)
        elif isinstance(value, dict) and isinstance(value.get("value"), str):
            # Some fields (e.g. description) are stored as {"type": "/type/text", "value": "..."}
            value["value"] = _unescape_html_entities(value["value"])
    for author in rec.get("authors", []):
        for field in ("name", "personal_name", "bio", "title", "death_date"):
            if isinstance(author.get(field), str):
                author[field] = _unescape_html_entities(author[field])

    # Split subtitle if required and not already present
    if ":" in rec.get("title", "") and not rec.get("subtitle"):
        title, subtitle = split_subtitle(rec.get("title", ""))
        if subtitle:
            rec["title"] = title
            rec["subtitle"] = subtitle

    rec = normalize_record_bibids(rec)

    # deduplicate authors
    rec["authors"] = uniq(rec.get("authors", []), dicthash)

    # Validation by parse_data(), prior to calling load(), requires facially
    # valid publishers. If data are unavailable, we provide throw-away data
    # which validates. We use ["????"] as an override, but this must be
    # removed prior to import.
    if rec.get("publishers") == ["????"]:
        rec.pop("publishers")

    # Remove suspect publication dates from certain sources (e.g. 1900 from Amazon).
    if any(
        source_record.split(":")[0] in SOURCE_RECORDS_REQUIRING_DATE_SCRUTINY and rec.get("publish_date") in SUSPECT_PUBLICATION_DATES
        for source_record in rec["source_records"]
    ):
        rec.pop("publish_date")


def validate_record(rec: dict) -> None:
    """
    Check for:
        - publication years too old from non-exempt sources (e.g. Amazon);
        - publish dates in a future year;
        - independently published books; and
        - books that need an ISBN and lack one.

    Each check raises an error or returns None.

    If all the validations pass, implicitly return None.
    """
    source_records = rec.get("source_records", [])
    source_records = source_records if isinstance(source_records, list) else [source_records]

    if any(rec.startswith("ia:") for rec in source_records):
        return None

    # Only validate publication year if a year is found.
    if publication_year := get_publication_year(rec.get("publish_date")):
        if publication_too_old_and_not_exempt(rec):
            raise PublicationYearTooOld(publication_year)
        elif published_in_future_year(publication_year):
            raise PublishedInFutureYear(publication_year)

    if is_independently_published(rec.get("publishers", [])):
        raise IndependentlyPublished

    if needs_isbn_and_lacks_one(rec):
        raise SourceNeedsISBN


def find_match(rec: dict, edition_pool: dict) -> str | None:
    """Use rec to try to find an existing edition key that matches."""
    return find_quick_match(rec) or find_threshold_match(rec, edition_pool)


def update_edition_with_rec_data(rec: dict, account_key: str | None, edition: Edition, save: bool) -> bool:
    """
    Enrich the Edition by adding certain fields present in rec but absent
    in edition.

    NOTE: This modifies the passed-in Edition in place.
    """
    need_edition_save = False
    # Add cover to edition
    if "cover" in rec and not edition.get_covers():
        cover_url = rec["cover"]
        if save:
            cover_id = add_cover(cover_url, edition.key, account_key=account_key)
        else:
            # Something to indicate that it will exist if we're just previewing
            # Must be a number for downstream code to work
            cover_id = -2

        if cover_id:
            edition["covers"] = [cover_id]
            need_edition_save = True

    # Add ocaid to edition (str), if needed
    if "ocaid" in rec and not edition.ocaid:
        edition["ocaid"] = rec["ocaid"]
        need_edition_save = True

    # Fields which have their VALUES added if absent.
    edition_list_fields = [
        "local_id",
        "lccn",
        "lc_classifications",
        "oclc_numbers",
        "source_records",
        "languages",
    ]
    edition_dict: dict = edition.dict()
    for field in edition_list_fields:
        if field not in rec:
            continue

        existing_values = edition_dict.get(field, []) or []
        rec_values = rec.get(field, [])

        # Languages in `rec` are ['eng'], etc., but import requires dict-style.
        if field == "languages":
            formatted_languages = format_languages(languages=rec_values)
            supplemented_values = existing_values + [lang for lang in formatted_languages if lang not in existing_values]
        else:
            case_folded_values = [v.casefold() for v in existing_values]
            supplemented_values = existing_values + [v for v in rec_values if v.casefold() not in case_folded_values]

        if existing_values != supplemented_values:
            edition[field] = supplemented_values
            need_edition_save = True

    # Fields that are added as a whole if absent. (Individual values are not added.)
    other_edition_fields = [
        "description",
        "number_of_pages",
        "publishers",
        "publish_date",
    ]
    for f in other_edition_fields:
        if f not in rec or not rec[f]:
            continue
        if f not in edition:
            edition[f] = rec[f]
            need_edition_save = True

    # Add new identifiers (dict values, so different treatment from lists above.)
    if "identifiers" in rec:
        identifiers = defaultdict(list, edition.dict().get("identifiers", {}))
        for k, vals in rec["identifiers"].items():
            identifiers[k].extend(vals)
            identifiers[k] = list(set(identifiers[k]))
        if edition.dict().get("identifiers") != identifiers:
            edition["identifiers"] = identifiers
            need_edition_save = True

    return need_edition_save


def update_work_with_rec_data(rec: dict, edition: Edition, work: dict[str, Any], need_work_save: bool) -> bool:
    """
    Enrich the Work by adding certain fields present in rec but absent
    in work.

    NOTE: This modifies the passed-in Work in place.
    """
    # Add subjects to work, if not already present
    if "subjects" in rec:
        work_subjects: list[str] = list(work.get("subjects", []))
        rec_subjects: list[str] = rec.get("subjects", [])
        deduped_subjects = uniq(itertools.chain(work_subjects, rec_subjects), lambda item: item.casefold())

        if work_subjects != deduped_subjects:
            work["subjects"] = deduped_subjects
            need_work_save = True

    # Add cover to work, if needed
    if not work.get("covers") and edition.get_covers():
        work["covers"] = [edition["covers"][0]]
        need_work_save = True

    # Add description to work, if needed
    if not work.get("description") and edition.get("description"):
        work["description"] = edition["description"]
        need_work_save = True

    # Add authors to work, if needed
    if not work.get("authors"):
        authors = [author_import_record_to_author(a) for a in rec.get("authors", [])]
        work["authors"] = [{"type": {"key": "/type/author_role"}, "author": a.get("key")} for a in authors if a.get("key")]
        if work.get("authors"):
            need_work_save = True

    # Add new work_identifiers, merging with any already on the work.
    if "work_identifiers" in rec:
        existing_raw = work.get("identifiers") or {}
        existing = existing_raw.dict() if hasattr(existing_raw, "dict") else dict(existing_raw)
        # Deep-copy lists to avoid aliasing existing[k] through the defaultdict
        identifiers = defaultdict(list, {k: list(v) for k, v in existing.items()})
        for k, vals in rec["work_identifiers"].items():
            identifiers[k].extend(vals)
            identifiers[k] = list(set(identifiers[k]))
        new_ids = dict(identifiers)
        if existing != new_ids:
            work["identifiers"] = new_ids
            need_work_save = True

    return need_work_save


def should_overwrite_promise_item(edition: Edition, from_marc_record: bool = False) -> bool:
    """
    Returns True for revision 1 promise items with MARC data available.

    Promise items frequently have low quality data, and MARC data is high
    quality. Overwriting revision 1 promise items with MARC data ensures
    higher quality records and eliminates the risk of obliterating human edits.
    """
    if edition.get("revision") != 1 or not from_marc_record:
        return False

    # Promise items are always index 0 in source_records.
    return bool(safeget(lambda: edition["source_records"][0], "").startswith("promise"))


def load(
    rec: dict,
    account_key=None,
    from_marc_record: bool = False,
    save: bool = True,
) -> dict:
    """Add/match an edition, then upsert any provider ``acquisitions`` it carries.

    ``acquisitions`` is not edition data — it is pulled off the record and, once
    the edition/work are created or matched, written to the acquisitions table
    keyed on ``(provider_name, local_id)`` with the resolved work/edition ids.
    The catalog logic itself lives in :func:`_load`. (#12844)
    """
    acquisitions = rec.pop("acquisitions", None)
    reply = _load(rec, account_key=account_key, from_marc_record=from_marc_record, save=save)
    if acquisitions and reply.get("success"):
        if save:
            _save_acquisitions(reply, acquisitions)
        else:
            # Previews write nothing, so report what an import would add.
            reply["acquisitions"] = acquisitions
    return reply


def _save_acquisitions(reply: dict, acquisitions: list[dict]) -> None:
    """Upsert acquisition rows for a just-created/matched edition (#12844).

    One row per ``(provider_name, local_id)``, whose ``data`` is
    ``{"acquisitions": [...]}`` holding EVERY acquisition the publication
    offers -- price, epub, html -- rather than only the last one written.

    Guard: an acquisition is only written when its ``provider_name`` names a
    feed registered in ``feed_registry``. ImportBot posts feed records to the
    (privileged, ``can_write``-gated) ``/api/import`` endpoint, so the trust
    boundary can't be the endpoint — it's feed-registry membership. Acquisitions
    naming an unregistered provider are dropped, so a caller cannot mint
    acquisitions for an arbitrary (unregistered) provider.

    Scope of the guarantee (v1): this checks the provider *name* only. It does
    NOT validate the acquisition's ``local_id`` against the record's identifiers
    or constrain ``data.url``/price. A privileged import caller is therefore
    trusted not to forge acquisition *content* for a registered provider;
    tightening that is deferred. Acquisitions missing the required keys are
    skipped rather than raising.

    The ``FeedRegistry.provider_names()`` read is unguarded ON PURPOSE — unlike
    ``import_validator`` (which keeps a try/except because validation runs in
    DB-less contexts), this only runs inside the import pipeline where the DB and
    ``feed_registry`` table always exist. Don't add a guard here; don't remove
    the validator's.
    """
    from openlibrary.bookworm.registry import FeedRegistry
    from openlibrary.core.acquisitions import Acquisition

    registered = FeedRegistry.provider_names()
    work_id = int(extract_numeric_id_from_olid(reply["work"]["key"]))
    edition_id = int(extract_numeric_id_from_olid(reply["edition"]["key"]))
    # Group by the row's identity before writing. `acquisitions` is UNIQUE on
    # (local_id, provider_name), so upserting each acquisition of a publication
    # separately made them overwrite one another and only the LAST survived --
    # a Gutenberg book offering epub, html and txt kept one link, and a
    # publication with both a price and a download kept whichever came last.
    # One row now holds all of them.
    grouped: dict[tuple[str, str], list[dict]] = {}
    for acq in acquisitions:
        provider_name = acq.get("provider_name")
        local_id = acq.get("local_id")
        if not provider_name or not local_id:
            logger.warning("Skipping malformed acquisition (missing provider_name/local_id): %r", acq)
            continue
        if provider_name not in registered:
            logger.warning("Dropping acquisition for unregistered provider %r", provider_name)
            continue
        grouped.setdefault((provider_name, local_id), []).append(acq.get("data") or {})

    for (provider_name, local_id), entries in grouped.items():
        # The whole set is written, not merged into what is already there: the
        # feed is authoritative for its own publication, so a link the provider
        # has withdrawn must disappear rather than linger forever. A dict rather
        # than a bare list so provider-level fields can be added later without
        # breaking readers.
        Acquisition.upsert(
            work_id=work_id,
            edition_id=edition_id,
            provider_name=provider_name,
            local_id=local_id,
            data={"acquisitions": entries},
        )


def _load(
    rec: dict,
    account_key=None,
    from_marc_record: bool = False,
    save: bool = True,
) -> dict:
    """Given a record, tries to add/match that edition in the system.

    Record is a dictionary containing all the metadata of the edition.
    The following fields are mandatory:

        * title: str
        * source_records: list

    :param rec: Edition record to add
    :param from_marc_record: whether the record is based on a MARC record.
    :param save: Whether to actually save
    :return: a response dict, same as load_data()
    """
    if not is_promise_item(rec):
        validate_record(rec)

    normalize_import_record(rec)

    # Resolve an edition if possible, or create and return one if not.
    edition_pool = build_pool(rec)
    if not edition_pool:
        # No match candidates found, add edition
        return load_data(rec, account_key=account_key, save=save)

    match = find_match(rec, edition_pool)
    if not match:
        # No match found, add edition
        return load_data(rec, account_key=account_key, save=save)

    # We have an edition match at this point
    need_work_save = need_edition_save = False
    work: dict[str, Any]
    existing_edition: Edition = site.get().get(match)

    # check for, and resolve, author redirects
    for a in existing_edition.authors:
        while is_redirect(a):
            if a in existing_edition.authors:
                existing_edition.authors.remove(a)
            a = site.get().get(a.location)
            if not is_redirect(a):
                existing_edition.authors.append(a)

    if existing_edition.get("works"):
        work = existing_edition.works[0].dict()
        work_created = False
    else:
        # Found an edition without a work
        work_created = need_work_save = need_edition_save = True
        work = new_work(existing_edition.dict(), rec)
        existing_edition.works = [{"key": work["key"]}]

    # Send revision 1 promise item editions to the same pipeline as new editions
    # because we want to overwrite most of their data.
    if should_overwrite_promise_item(edition=existing_edition, from_marc_record=from_marc_record):
        return load_data(
            rec,
            account_key=account_key,
            existing_edition=existing_edition,
            save=save,
        )

    need_edition_save = update_edition_with_rec_data(rec=rec, account_key=account_key, edition=existing_edition, save=save)
    need_work_save = update_work_with_rec_data(rec=rec, edition=existing_edition, work=work, need_work_save=need_work_save)

    edits: list[dict] = []
    reply: dict = {
        "success": True,
        "edition": {"key": match, "status": "matched"},
        "work": {"key": work["key"], "status": "matched"},
    }

    if not save:
        reply["preview"] = True
        reply["edits"] = edits

    if need_edition_save:
        reply["edition"]["status"] = "modified"  # type: ignore[index]
        edits.append(existing_edition.dict())
    if need_work_save:
        reply["work"]["status"] = "created" if work_created else "modified"  # type: ignore[index]
        edits.append(work)

    if save:
        if edits:
            site.get().save_many(edits, comment="import existing book", action="edit-book")
        if "ocaid" in rec:
            update_ia_metadata_for_ol_edition(match.split("/")[-1])

    return reply


def setup():
    setup_requests()


setup()
