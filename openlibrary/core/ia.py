"""Library for interacting with archive.org."""

import datetime as dt
import logging
from collections.abc import Callable, Generator
from urllib.parse import urlencode

import httpx
import web

from infogami import config
from infogami.utils import stats
from openlibrary.core import cache
from openlibrary.utils import server_timing
from openlibrary.utils.async_utils import cache_per_event_loop

logger = logging.getLogger("openlibrary.ia")

IA_BASE_URL = "https://archive.org"

# ---------------------------------------------------------------------------
# "What is a book?" — the canonical IA import / reconcile query definition.
#
# Source of truth: Mek's internal `what-is-a-book` research notebook (lineage:
# issue #732). Codifying it here resolves #8290 ("Update ia.py IA import cron
# queries"), which was blocked since 2023 because the manual IA sync query
# could not be reproduced in-repo.
#
# The constants below are a *verbatim* transcription of the notebook's named
# lists. The notebook holds the definition's values; the fully *assembled*
# query strings additionally live in the research colab. `build_what_is_a_book_query()`
# reassembles them from these constants, with every field mapping and quoting
# decision documented, so the codified query can be checked against the colab.
#
# One definition, two consumers: the daily import cron (`get_candidates_url`)
# and the OL<->IA reconcile/overlap query both read these constants, so the two
# cannot drift (the original motivation of #8290).
# ---------------------------------------------------------------------------

# An IA item is "ready" to import once republishing is finalized. The notebook's
# executable REQUIRED_FIELDS uses repub_state (4 OR 19 OR 20 OR 22 OR 23); its
# prose (markdown) additionally lists `6`. We follow the *executable* constant:
# this adds `23` vs. today's code and omits `6`.
#   DISCREPANCY (deferred to review): the prose/code mismatch on `6` is material
#   -- ~153K IA items are repub_state:6 vs. ~4.9K at repub_state:23 (as of
#   2026-11-29). See the PR body; do not silently resolve.
REPUB_STATES = ["4", "19", "20", "22", "23"]
# Back-compat alias (was ["4", "19", "20", "22"]; now adds "23").
VALID_READY_REPUB_STATES = REPUB_STATES

# A book must be shelved in one of these vouched-for IA collections (notebook
# APPROVED_COLLECTIONS)...
APPROVED_COLLECTIONS = [
    "internetarchivebooks",
    "toronto",
    "greekgovernmentgazette",
    "europeanlibraries",
    "booksbylanguage",
    "americana",
    "printdisabled",
]
# ...or in an explicitly exempt collection: an escape hatch carried over from
# OL's prior code (NOT in the notebook) for allowlisted archiving partners.
EXEMPT_COLLECTION_NAMES = ["thoth-archiving-network"]
# Back-compat alias: prior code stored these pre-prefixed as query clauses.
EXEMPT_COLLECTIONS = [f"collection:{name}" for name in EXEMPT_COLLECTION_NAMES]

# Minimal metadata every book must carry (notebook REQUIRED_FIELDS, minus the
# repub_state clause, which is assembled from REPUB_STATES above). Each entry is
# already a `field:clause`.
REQUIRED_FIELDS = [
    "mediatype:texts",
    "format:pdf",
    "date:*",
    "creator:*",
    "title:*",
    "scanningcenter:*",
]

# Minimum length heuristic (notebook MIN_LENGTH): if an item reports an
# imagecount it must be >= 10 pages, unless it has an ISBN (then we trust it).
MIN_LENGTH = "(imagecount:[10 TO 9999] OR isbn:*)"

# Hard field exclusions (notebook EXCLUDED_FIELDS), already negated:
#   -issn:*  -> serials carry an ISSN; this is the primary serial HARD-EXCLUDE.
#   -source:folio -> FOLIO-digitized items are not books.
#   -simplelists__flagged_as_bad_metadata:* -> human-flagged bad metadata.
EXCLUDED_FIELDS = [
    "-issn:*",
    "-source:folio",
    "-simplelists__flagged_as_bad_metadata:*",
]

# Item "kinds" that are not books (notebook EXCLUDED_KINDS). Negated against the
# `subject` field: per the notebook's own Text Sub-types analysis, magazines and
# newspapers are identified by subject (e.g. subject:(newspaper OR magazine)).
EXCLUDED_KINDS = ["newspaper", "magazine"]

# Topical subjects that indicate a non-book (notebook EXCLUDED_SUBJECTS).
# Negated against `subject`.
EXCLUDED_SUBJECTS = ["journal", "logbook", "report", "thesis", "theses", "yearbook"]

# Collections that are not book collections (notebook EXCLUDED_COLLECTIONS).
# Negated against `collection`. Values are verbatim; quoted entries contain
# wildcards (e.g. "*report*") and are passed through to IA as-is.
EXCLUDED_COLLECTIONS = [
    "sim_microfilm",
    "microfilm",
    "periodicals",
    "microfiche",
    "journals",
    "opensource",
    "additional_collections",
    "dlarc",
    '"dlarc-*"',
    "larc",
    "theses-and-dissertations",
    "spiritualfrontiersarchive",
    "fedlink",
    "newmannumismatic",
    "medicalofficerofhealthreports",
    "uoftgovpubs",
    '"*theses"',
    '"*report*"',
    '"*documents"',
    "officeofthepresident",
    "statisticscanada",
    "newyorkstatedepartmentoftransportation",
    '"*yearbook*"',
]

# Creators that indicate a non-book (notebook EXCLUDED_CREATORS). Negated
# against `creator`. Multi-word values are quoted at assembly time.
EXCLUDED_CREATORS = [
    "court",
    "United States.: National Recovery Administration",
    '"*census"',
]

# Titles that indicate a non-book (notebook EXCLUDED_TITLES). Negated against
# `title`. "[serial]" is part of the serial HARD-EXCLUDE.
EXCLUDED_TITLES = ["census", '"annual report"', '"[serial]"']

# Noindex rule (notebook NOINDEX_EXCLUSIONS): drop items marked both
# noindex:true and neverindex:*.
NOINDEX_EXCLUSION = "-(noindex:true AND neverindex:*)"


def _quote_query_value(value: str) -> str:
    """Quote an IA query value for safe use inside a `field:(a OR b)` group.

    - already-quoted values (including wildcard patterns like `"*report*"`) are
      passed through unchanged;
    - values containing whitespace or a colon are wrapped in double quotes so
      Lucene treats them as a single phrase (e.g. the EXCLUDED_CREATORS entry
      `United States.: National Recovery Administration`);
    - plain single tokens are left bare.
    """
    v = value.strip()
    if len(v) >= 2 and v.startswith('"') and v.endswith('"'):
        return v
    if any(c in v for c in " \t:"):
        return f'"{v}"'
    return v


def grouped_or(field: str, values: list[str]) -> str:
    """Join values into `field:(v1 OR v2 OR ...)` (mirrors the notebook helper)."""
    joined = " OR ".join(_quote_query_value(v) for v in values)
    return f"{field}:({joined})"


def build_what_is_a_book_query(*, require_min_length: bool = True, extra_clauses: list[str] | None = None) -> str:
    """Assemble the canonical "what is a book" IA advancedsearch query.

    Reassembles the notebook definition from the module constants above. Both
    the daily import cron and the OL<->IA reconcile/overlap query consume this
    (pass `extra_clauses` to add e.g. `-openlibrary_edition:*` for the unlinked
    pool). Field mappings and quoting are documented at each constant; the
    assembled string can be cross-checked against the research colab.

    :param require_min_length: include the MIN_LENGTH (imagecount/isbn) clause.
    :param extra_clauses: additional AND-clauses appended to the query.
    """
    repub_clause = "repub_state:(" + " OR ".join(REPUB_STATES) + ")"
    collection_membership = f"({grouped_or('collection', APPROVED_COLLECTIONS)} OR {grouped_or('collection', EXEMPT_COLLECTION_NAMES)})"

    clauses = [
        *REQUIRED_FIELDS,
        repub_clause,
        *([MIN_LENGTH] if require_min_length else []),
        collection_membership,
        *EXCLUDED_FIELDS,
        f"-{grouped_or('subject', EXCLUDED_KINDS)}",
        f"-{grouped_or('collection', EXCLUDED_COLLECTIONS)}",
        f"-{grouped_or('subject', EXCLUDED_SUBJECTS)}",
        f"-{grouped_or('creator', EXCLUDED_CREATORS)}",
        NOINDEX_EXCLUSION,
        f"-{grouped_or('title', EXCLUDED_TITLES)}",
    ]
    if extra_clauses:
        clauses.extend(extra_clauses)
    return " AND ".join(clauses)


session = httpx.Client(transport=server_timing.TimedSyncTransport("ia"))
get_async_session = cache_per_event_loop(lambda: httpx.AsyncClient(transport=server_timing.TimedTransport("ia")))


def setup(config):
    """Initializes this module from openlibrary config."""
    global IA_BASE_URL

    IA_BASE_URL = config.get("ia_base_url", "https://archive.org")


def get_api_response(url: str, params: dict | None = None) -> dict:
    """
    Makes an API GET request to archive.org, collects stats
    Returns a JSON dict.
    :param dict params: url parameters
    """
    api_response = {}
    stats.begin("archive.org", url=url)
    try:
        r = session.get(url, params=params, timeout=3, extensions={"server_timing": "ia-metadata"})
        if r.status_code == httpx.codes.OK:
            api_response = r.json()
        else:
            logger.info(f"{r.status_code} response received from {url}")
    except Exception:
        logger.exception(f"Exception occurred accessing {url}.")
    stats.end()
    return api_response


def save_page_now(url: str, access_key: str | None = None, secret_key: str | None = None) -> str:
    """Archive a URL using the Internet Archive Save Page Now API.

    Returns job_id on success, or an error string like "NO_CREDENTIALS",
    "ERROR_HTTP_<code>", or "ERROR_EXCEPTION_<msg>" on failure.
    """
    if not access_key or not secret_key:
        access_key, secret_key = get_ia_s3_keys()

    if not access_key or not secret_key:
        return "NO_CREDENTIALS"

    headers = {
        "Authorization": f"LOW {access_key}:{secret_key}",
        "Accept": "application/json",
    }
    data = {"url": url}

    try:
        r = session.post("https://web.archive.org/save", headers=headers, data=data, timeout=30)
        if r.status_code == 200:
            try:
                result = r.json()
            except ValueError:
                return f"ERROR_NO_JOB_ID_{r.status_code}"
            return result.get("job_id", f"ERROR_NO_JOB_ID_{r.status_code}")
        else:
            return f"ERROR_HTTP_{r.status_code}"
    except (httpx.RequestException, ValueError) as e:
        return f"ERROR_EXCEPTION_{str(e)[:50]}"


def get_ia_s3_keys() -> tuple[str | None, str | None]:
    """Resolve IA S3 creds via infogami config."""
    spn_config = config.get("ol_spn_api_s3", {})
    return spn_config.get("s3_key"), spn_config.get("s3_secret")


def get_metadata_direct(itemid: str, only_metadata: bool = True, cache: bool = True) -> dict:
    """
    Fetches metadata by querying the archive.org metadata API, without local caching.
    :param bool cache: if false, requests uncached metadata from archive.org
    :param bool only_metadata: whether to get the metadata without any processing
    """
    url = f"{IA_BASE_URL}/metadata/{web.safestr(itemid.strip())}"
    params = {}
    if cache is False:
        params["dontcache"] = 1
    full_json = get_api_response(url, params)
    return extract_item_metadata(full_json) if only_metadata else full_json


get_metadata: Callable[[str], dict] = cache.memcache_memoize(get_metadata_direct, key_prefix="ia.get_metadata", timeout=5 * cache.MINUTE_SECS)


def extract_item_metadata(item_json: dict) -> dict:
    metadata = process_metadata_dict(item_json.get("metadata", {}))
    if metadata:
        # if any of the files is access restricted, consider it as
        # an access-restricted item.
        files = item_json.get("files", [])
        metadata["access-restricted"] = any(f.get("private") == "true" for f in files)

        # remember the filenames to construct download links
        metadata["_filenames"] = [f["name"] for f in files]
    return metadata


def process_metadata_dict(metadata: dict) -> dict[str, str | list[str] | bool]:
    """Process metadata dict to make sure multi-valued fields like
    collection and external-identifier are always lists.

    The metadata API returns a list only if a field has more than one value
    in _meta.xml. This puts burden on the application to handle both list and
    non-list cases. This function makes sure the known multi-valued fields are
    always lists.
    """
    multivalued = {"collection", "external-identifier", "isbn", "subject", "oclc-id"}

    def process_item(k, v):
        if k in multivalued and not isinstance(v, list):
            v = [v]
        elif k not in multivalued and isinstance(v, list):
            v = v[0]
        return (k, v)

    return dict(process_item(k, v) for k, v in metadata.items() if v)


def locate_item(itemid: str) -> tuple[str | None, str | None]:
    """Returns (hostname, path) for the item."""
    d = get_metadata_direct(itemid, only_metadata=False)
    return d.get("server"), d.get("dir")


def edition_from_item_metadata(itemid: str, metadata: dict) -> ItemEdition | None:
    """Converts the item metadata into a form suitable to be used as edition
    in Open Library.

    This is used to show fake editon pages like '/books/ia:foo00bar' when
    that item is not yet imported into Open Library.
    """
    if ItemEdition.is_valid_item(itemid, metadata):
        e = ItemEdition(itemid)
        e.add_metadata(metadata)
        return e
    return None


def get_cover_url(item_id: str) -> str:
    """Gets the URL of the archive.org item's cover page."""
    base_url = f"{IA_BASE_URL}/services/img/{item_id}/full/pct:600/0/"
    cover_response = session.head(base_url + "default.jpg", follow_redirects=True)
    if cover_response.status_code == 404:
        return get_fallback_cover_url(item_id)
    return base_url + "default.jpg"


def get_fallback_cover_url(item_id: str) -> str:
    """Gets the URL of the archive.org item's title (or cover) page."""
    base_url = f"{IA_BASE_URL}/download/{item_id}/page/"
    title_response = session.head(base_url + "title.jpg", follow_redirects=True)
    if title_response.status_code == 404:
        return base_url + "cover.jpg"
    return base_url + "title.jpg"


def get_item_manifest(item_id: str, item_server: str, item_path: str) -> dict:
    url = f"https://{item_server}/BookReader/BookReaderJSON.php"
    url += f"?itemPath={item_path}&itemId={item_id}&server={item_server}"
    return get_api_response(url)


def get_item_status(itemid: str, metadata: dict, **server) -> str:
    item_server = server.pop("item_server", None)
    item_path = server.pop("item_path", None)
    return ItemEdition.get_item_status(itemid, metadata, item_server=item_server, item_path=item_path)


class ItemEdition(dict):
    """Class to convert item metadata into edition dict."""

    def __init__(self, itemid: str) -> None:
        dict.__init__(self)
        self.itemid: str = itemid
        self.metadata: dict = {}

        timestamp = {"type": "/type/datetime", "value": "2010-01-01T00:00:00"}

        self.update(
            {
                "key": "/books/ia:" + itemid,
                "type": {"key": "/type/edition"},
                "title": itemid,
                "ocaid": itemid,
                "revision": 1,
                "created": timestamp,
                "last_modified": timestamp,
            }
        )

    @classmethod
    def get_item_status(
        cls,
        itemid: str,
        metadata: dict,
        item_server: str | None = None,
        item_path: str | None = None,
    ) -> str:
        """Returns the status of the item related to importing it in OL.

        Possible return values are:

        * ok
        * not-texts-item
        * bad-repub-state
        * no-imagecount
        * prefix-blacklisted
        * noindex-true
        * no-ol-import
        """
        # Not a book, or scan not complete or no images uploaded
        if metadata.get("mediatype") != "texts":
            return "not-texts-item"

        if metadata.get("repub_state", "4") not in VALID_READY_REPUB_STATES:
            return "bad-repub-state"

        if "imagecount" not in metadata:
            if not (item_server and item_path):
                return "no-imagecount"
            else:
                manifest = get_item_manifest(itemid, item_server, item_path)
                if not manifest.get("numPages"):
                    return "no-imagecount"

        # items start with these prefixes are not books
        ignore_prefixes = config.get("ia_ignore_prefixes", [])
        for prefix in ignore_prefixes:
            # ignore all JSTOR items
            if itemid.startswith(prefix):
                return "prefix-blacklisted"

        # Anand - Oct 2013
        # If an item is with noindex=true and it is not marked as
        # lending or printdisabled, ignore it.  It would have been
        # marked as noindex=true for some reason.
        collections = metadata.get("collection", [])
        if not isinstance(collections, list):
            collections = [collections]
        if metadata.get("noindex") == "true" and "printdisabled" not in collections and "inlibrary" not in collections:
            return "noindex-true"
        # Gio - April 2016
        # items with metadata no_ol_import=true will be not imported
        if metadata.get("no_ol_import", "").lower() == "true":
            return "no-ol-import"
        return "ok"

    @classmethod
    def is_valid_item(cls, itemid: str, metadata: dict) -> bool:
        """Returns True if the item with metadata can be usable as edition
        in Open Library.

        Items that are not book scans, darked or with noindex=true etc. are
        not eligible to be shown in Open Library.
        """
        return cls.get_item_status(itemid, metadata) == "ok"

    def add_metadata(self, metadata: dict) -> None:
        self.metadata = metadata
        self.add("title")
        self.add("description", "description")
        self.add_list("publisher", "publishers")
        self.add_list("creator", "author_names")
        self.add("date", "publish_date")
        self.add_isbns()

    def add(self, key: str, key2: str | None = None) -> None:
        metadata = self.metadata

        key2 = key2 or key
        if value := metadata.get("key"):
            if isinstance(value, list):
                value = [v for v in value if v != {}]
                if value:
                    if isinstance(value[0], str):
                        value = "\n\n".join(value)
                    else:
                        value = value[0]
                else:
                    # empty list. Ignore.
                    return

            self[key2] = value

    def add_list(self, key: str, key2: str) -> None:
        metadata = self.metadata

        key2 = key2 or key
        if value := metadata.get("key"):
            if not isinstance(value, list):
                value = [value]
            self[key2] = value

    def add_isbns(self) -> None:
        isbn_10 = []
        isbn_13 = []
        if isbns := self.metadata.get("isbn"):
            for isbn in isbns:
                isbn = isbn.replace("-", "").strip()
                if len(isbn) == 13:
                    isbn_13.append(isbn)
                elif len(isbn) == 10:
                    isbn_10.append(isbn)
        if isbn_10:
            self["isbn_10"] = isbn_10
        if isbn_13:
            self["isbn_13"] = isbn_13


def get_candidates_url(
    day: dt.date,
    marcs: bool = True,
) -> str:
    """Daily import-cron query: items finalized on `day` that may need importing.

    This is the narrower, indexdate-sliced consumer of the shared "what is a
    book" definition. It reads the canonical REPUB_STATES / EXEMPT_COLLECTIONS
    constants (so it stays in lock-step with `build_what_is_a_book_query()`),
    and adds its own daily-slice and MARC requirements on top. The full-corpus
    membership query (all notebook exclusions) is `build_what_is_a_book_query()`.
    """
    DAY = dt.timedelta(days=1)
    hard_requirements = " AND ".join(
        [
            "mediatype:texts",
            f"indexdate:{day}*",
            "!collection:litigationworks",
            "!is_dark:true",
            # Fetch back to items added before the day of interest, since items
            # sometimes take a few days to process into the collection.
            f"addeddate:[{day - 60 * DAY} TO {day + 1 * DAY}]",
        ]
    )
    repub_states = " OR ".join(f"repub_state:{state}" for state in VALID_READY_REPUB_STATES)
    soft_requirements = " AND ".join(
        [
            f"({repub_states})",
            "scanningcenter:*",
            "scanner:*",
            "scandate:*",
            "format:pdf",
            # TODO: format:marc seems to be getting more records than expected
            *(["format:marc"] if marcs else []),
            "!collection:opensource",
            "!collection:additional_collections",
            "!noindex:true",
        ]
    )
    exempt_collections = " OR ".join(EXEMPT_COLLECTIONS)

    params = {
        "q": f"({hard_requirements}) AND (({soft_requirements}) OR ({exempt_collections}))",
        "fl": "identifier,format",
        "service": "metadata__unlimited",
        "rows": "100000",  # This is the max, I believe
        "output": "json",
    }

    return f"{IA_BASE_URL}/advancedsearch.php?" + urlencode(params)


def get_candidate_ocaids(
    day: dt.date,
    marcs: bool = True,
) -> Generator[str]:
    """
    Returns a list of identifiers that were finalized on the provided
    day, which may need to be imported into Open Library.

    :param day: only find items modified on this given day
    :param marcs: require MARCs present?
    """
    url = get_candidates_url(day, marcs=marcs)
    results = session.get(url).json()["response"]["docs"]
    assert len(results) < 100_000, f"100,000 results returned for {day}"

    for row in results:
        if marcs:
            # Exclude MARC Source since this doesn't contain the actual MARC data
            formats = {fmt.lower() for fmt in row.get("format", [])}
            if not formats & {"marc", "marc binary"}:
                continue
        yield row["identifier"]
