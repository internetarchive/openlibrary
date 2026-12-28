"""Library for interacting with archive.org."""

import datetime as dt
import logging
import urllib.parse
from collections.abc import Callable, Generator
from urllib.parse import urlencode

import httpx2
import web

from infogami import config
from infogami.utils import stats
from openlibrary.core import async_cache, cache
from openlibrary.utils import server_timing
from openlibrary.utils.async_utils import cache_per_event_loop

logger = logging.getLogger("openlibrary.ia")

IA_BASE_URL = "https://archive.org"
VALID_READY_REPUB_STATES = ["4", "19", "20", "22"]
EXEMPT_COLLECTIONS = ["collection:thoth-archiving-network"]
session = httpx2.Client(transport=server_timing.TimedSyncTransport("ia"))
get_async_session = cache_per_event_loop(lambda: httpx2.AsyncClient(transport=server_timing.TimedTransport("ia")))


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
        if r.status_code == httpx2.codes.OK:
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
    except (httpx2.RequestException, ValueError) as e:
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


get_metadata: Callable[[str], dict] = cache.background_memoize(get_metadata_direct, key_prefix="ia.get_metadata", timeout=5 * cache.MINUTE_SECS)


class MetadataUnavailableError(Exception):
    """archive.org didn't return the item's metadata in the last five minutes."""


async def _fetch_item_metadata(itemid: str, failed_key: str, http_timeout: float | httpx2.Timeout) -> dict:
    """Raises ``MetadataUnavailableError``, and keeps raising it without asking again while ``failed_key`` is set."""
    # Without this, while archive.org is down every request would wait out the timeout again for each of its items.
    if await async_cache.cache.get(failed_key):
        raise MetadataUnavailableError(itemid)
    url = f"{IA_BASE_URL}/metadata/{web.safestr(itemid.strip())}"
    try:
        r = await get_async_session().get(url, timeout=http_timeout, extensions={"server_timing": "ia-metadata"})
        r.raise_for_status()
        item = r.json()
    except (httpx2.HTTPError, ValueError) as e:
        logger.exception(f"Could not fetch archive.org metadata for {itemid}.")
        await async_cache.cache.set(failed_key, True, expire=5 * cache.MINUTE_SECS)
        raise MetadataUnavailableError(itemid) from e
    return item


# ``early`` serves a day-old value while one caller refreshes it, but lets every process fetch a new item at once.
# The locked cache under it is only reached when ``early`` calls through, so hits never lock.
@async_cache.cache.early(ttl="7d", early_ttl="1d")
@async_cache.cache(ttl="1m", lock=True, lock_check_interval=0.2)
async def _get_download_options_cached(itemid: str) -> dict:
    # Nothing waits on this but the browser. Connecting and waiting for a pooled connection stay short,
    # so an unreachable archive.org can't tie up the pool that other lookups share.
    failed_key = f"ia.download_options.failed:{itemid}"
    item = await _fetch_item_metadata(itemid, failed_key, httpx2.Timeout(10, connect=3, pool=3))
    # A dark item has been taken down: archive.org answers, but with no metadata or files.
    if item.get("is_dark"):
        return {"restricted": True, "formats": {}}
    metadata = extract_item_metadata(item)
    if not metadata:
        await async_cache.cache.set(failed_key, True, expire=5 * cache.MINUTE_SECS)
        raise MetadataUnavailableError(itemid)
    restricted = is_access_restricted(metadata)
    return {"restricted": restricted, "formats": {} if restricted else download_links(itemid, metadata)}


async def get_download_options(itemid: str) -> dict | None:
    """``{"restricted": bool, "formats": {format: url}}`` for an item, or None if archive.org didn't say."""
    try:
        return await _get_download_options_cached(itemid)
    except MetadataUnavailableError:
        return None


@async_cache.cache.early(ttl="1d", early_ttl="5m")
async def _get_metadata_cached(itemid: str) -> dict:
    """Raises ``MetadataUnavailableError`` rather than returning a value, so a failure doesn't replace a cached value."""
    return extract_item_metadata(await _fetch_item_metadata(itemid, f"ia.get_metadata_async.failed:{itemid}", 3))


async def get_metadata_async(itemid: str) -> dict:
    """``get_metadata`` for async code: the item's metadata, or {} when archive.org can't be reached.

    Values more than five minutes old are returned and refreshed in the background; a failed refresh keeps them.
    """
    try:
        return await _get_metadata_cached(itemid)
    except MetadataUnavailableError:
        return {}


def is_access_restricted(metadata: dict) -> bool:
    """Whether an item's files are off limits to the public, given its ``extract_item_metadata`` result."""
    collections = metadata.get("collection", [])
    return bool(collections) and ("printdisabled" in collections or metadata.get("access-restricted") is True)


def download_links(itemid: str, metadata: dict) -> dict[str, str | None]:
    """A download URL for each format the item has a file for, preferring the file named after the item."""
    filenames = metadata.get("_filenames", [])

    def link(suffix: str) -> str | None:
        standard = itemid + suffix
        filename = standard if standard in filenames else next((f for f in filenames if f.endswith(suffix)), None)
        return f"{IA_BASE_URL}/download/{itemid}/{urllib.parse.quote(filename)}" if filename else None

    return {"pdf": link(".pdf"), "txt": link("_djvu.txt"), "epub": link(".epub"), "mobi": link(".mobi")}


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
        if itemid.startswith(("jstor-", "imslp-", "nasa_techdoc_", "gov.uscourts.", "pdfymirrors")):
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
