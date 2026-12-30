"""Module to provide data for solr indexer.

This module has all the logic for querying different sources for getting the
data required for solr.

Multiple data providers are supported, each is good for different use case.
"""

import asyncio
import itertools
import logging
import re
import typing
from collections.abc import Iterable, Sequence
from typing import TypedDict, cast

import httpx2
import requests
import web
from httpx2 import HTTPError
from web import DB

from openlibrary.core import ia
from openlibrary.core.bookshelves import Bookshelves
from openlibrary.core.env import get_ol_env
from openlibrary.core.ratings import Ratings, WorkRatingsSummary
from openlibrary.solr.utils import get_httpx_client, get_solr_base_url
from openlibrary.utils import extract_numeric_id_from_olid, request_context

if typing.TYPE_CHECKING:
    from infogami.infobase.client import Site
    from openlibrary.core.models import ThingReferenceDict

logger = logging.getLogger("openlibrary.solr.data_provider")

IA_METADATA_FIELDS = ("identifier", "boxid", "collection", "access-restricted-item")
OCAID_PATTERN = re.compile(r"^[^\s&#?/]+$")
# Bounds redirect-following so a redirect cycle can't loop forever.
MAX_REDIRECT_HOPS = 3
SUPPORTED_WORK_TAG_FIELDS = (
    "genres",
    "subgenres",
    "audiences",
    "content_warnings",
    "content_formats",
    "literary_forms",
    "awards",
)


def normalize_tag(tag: str | ThingReferenceDict) -> ThingReferenceDict:
    """Normalize a tag key or reference to a standard thing reference."""
    key = tag["key"] if isinstance(tag, dict) else tag
    return {"key": key}


def get_data_provider(type="default"):
    """Returns the data provider of given type."""
    if type == "default":
        return DatabaseDataProvider()
    else:
        raise ValueError("unknown data provider type: %s" % type)


def is_valid_ocaid(ocaid: str):
    return bool(OCAID_PATTERN.match(ocaid))


def partition[T](lst: Sequence[T], parts: int):
    """
    >>> list(partition([1,2,3,4,5,6], 1))
    [[1, 2, 3, 4, 5, 6]]
    >>> list(partition([1,2,3,4,5,6], 2))
    [[1, 2, 3], [4, 5, 6]]
    >>> list(partition([1,2,3,4,5,6], 3))
    [[1, 2], [3, 4], [5, 6]]
    >>> list(partition([1,2,3,4,5,6], 4))
    [[1], [2], [3], [4, 5, 6]]
    >>> list(partition([1,2,3,4,5,6], 5))
    [[1], [2], [3], [4], [5, 6]]
    >>> list(partition([1,2,3,4,5,6], 6))
    [[1], [2], [3], [4], [5], [6]]
    >>> list(partition([1,2,3,4,5,6], 7))
    [[1], [2], [3], [4], [5], [6]]

    >>> list(partition([1,2,3,4,5,6,7], 3))
    [[1, 2], [3, 4], [5, 6, 7]]

    >>> list(partition([], 5))
    []
    """
    if not lst:
        return

    total_len = len(lst)
    parts = min(total_len, parts)
    size = total_len // parts

    for i in range(parts):
        start = i * size
        end = total_len if (i == parts - 1) else ((i + 1) * size)
        yield lst[start:end]


class WorkReadingLogSolrSummary(TypedDict):
    readinglog_count: int
    want_to_read_count: int
    currently_reading_count: int
    already_read_count: int
    stopped_reading_count: int


class DataProvider:
    """
    DataProvider is the interface for solr updater
    to get additional information for building solr index.

    This is an abstract class and multiple implementations are provided
    in this module.
    """

    def __init__(self) -> None:
        self.ia_cache: dict[str, dict | None] = {}

    @staticmethod
    async def _get_lite_metadata(ocaids: Sequence[str], _recur_depth=0, _max_recur_depth=3):
        """
        For bulk fetch, some of the ocaids in Open Library may be bad
        and break archive.org ES fetches. When this happens, we (up to
        3 times) recursively split up the pool of ocaids to do as many
        successful sub-bulk fetches as we can and then when limit is
        reached, downstream code will fetch remaining ocaids individually
        (and skip bad ocaids)
        """
        if not ocaids or _recur_depth > _max_recur_depth:
            logger.warning("Max recursion exceeded trying fetch IA data", extra={"ocaids": ocaids})
            return []

        try:
            r = await get_httpx_client().get(
                "https://archive.org/advancedsearch.php",
                timeout=30,  # The default is silly short
                headers={
                    "x-application-id": "ol-solr",
                },
                params={
                    "doc_ids": ",".join(ocaids),
                    "rows": len(ocaids),
                    "fl": ",".join(IA_METADATA_FIELDS),
                    "output": "json",
                    # This is only available from prod
                    **({} if get_ol_env().LOCAL_DEV else {"service": "metadata__unlimited"}),
                },
            )
            r.raise_for_status()
            return r.json()["response"]["docs"]
        except HTTPError:
            logger.warning("IA bulk query failed")
        except ValueError, KeyError:
            logger.warning(f"IA bulk query failed {r.status_code}: {r.json()['error']}")

        # Only here if an exception occurred
        # there's probably a bad apple; try splitting the batch
        parts = await asyncio.gather(*(DataProvider._get_lite_metadata(part, _recur_depth=_recur_depth + 1) for part in partition(ocaids, 6)))
        return list(itertools.chain(*parts))

    @staticmethod
    async def _get_lite_metadata_direct(ocaid: str):
        try:
            r = await get_httpx_client().get(
                f"https://archive.org/metadata/{ocaid}/metadata",
                timeout=30,  # The default is silly short
            )
            r.raise_for_status()
            response = r.json()
            if "error" not in response:
                lite_metadata = {key: response["result"][key] for key in IA_METADATA_FIELDS if key in response["result"]}
                return lite_metadata
            else:
                return {
                    "error": response["error"],
                    "identifier": ocaid,
                }
        except HTTPError:
            logger.warning(f"Error fetching metadata for {ocaid}")
            return None

    async def get_document(self, key):
        """Returns the document with specified key from the database.

        :param str key: type-prefixed key (ex: /books/OL1M)
        :rtype: dict
        """
        raise NotImplementedError

    def get_metadata(self, identifier: str):
        if identifier in self.ia_cache:
            logger.debug("IA metadata cache hit")
            return self.ia_cache[identifier]
        elif not is_valid_ocaid(identifier):
            return None
        else:
            logger.debug("IA metadata cache miss")
            return ia.get_metadata_direct(identifier)

    async def preload_documents(self, keys: Iterable[str]):
        """
        Preload a set of documents in a single request. Should make subsequent calls to
        get_document faster.
        """
        pass

    async def preload_metadata(self, ocaids: list[str]):
        invalid_ocaids = {ocaid for ocaid in ocaids if not is_valid_ocaid(ocaid)}
        if invalid_ocaids:
            logger.warning(f"Trying to cache invalid OCAIDs: {invalid_ocaids}")
        valid_ocaids = list(set(ocaids) - invalid_ocaids)
        batches = list(itertools.batched(valid_ocaids, 250, strict=False))
        # Start them all async
        tasks = [asyncio.create_task(self._get_lite_metadata(b)) for b in batches]
        for task in tasks:
            for doc in await task:
                self.ia_cache[doc["identifier"]] = doc

        missing_ocaids = [ocaid for ocaid in valid_ocaids if ocaid not in self.ia_cache]
        # At most 6 requests at a time, starting the next as soon as one finishes, so a slow item doesn't hold up the others.
        limit = asyncio.Semaphore(6)

        async def fetch_direct(ocaid: str):
            async with limit:
                return await self._get_lite_metadata_direct(ocaid)

        for lite_metadata in await asyncio.gather(*(fetch_direct(ocaid) for ocaid in missing_ocaids)):
            if lite_metadata:
                self.ia_cache[lite_metadata["identifier"]] = lite_metadata

    def preload_editions_of_works(self, work_keys: Iterable[str]):
        """
        Preload the editions of the provided works. Should make subsequent calls to
        get_editions_of_work faster.

        :param list of str work_keys: type-prefixed keys to work keys (ex: /works/OL1W)
        :return: None
        """
        pass

    def get_cover_dimensions(self, cover_id: int) -> tuple[int, int] | None:
        """
        Returns the width and height of the cover with the given ID.

        :param int cover_id: The ID of the cover.
        :return: A tuple containing the width and height of the cover, or None if not found.
        """
        raise NotImplementedError

    def preload_cover_dimensions(self):
        """
        Preload the cover dimensions of the provided covers. Should make subsequent calls to
        get_cover_dimensions faster.

        :return: None
        """
        pass

    def find_redirects(self, key):
        """
        Returns keys of all things which redirect to this one.

        :param str key: type-prefixed key
        :rtype: list of str
        """
        raise NotImplementedError

    def get_editions_of_work(self, work):
        """

        :param dict work: work object
        :rtype: list of dict
        """
        raise NotImplementedError

    async def get_trending_data(self, work_key: str) -> dict:
        """
        Fetches the record's information from Solr.
        :param work_key: type-prefixed key, eg /works/OL1W
        """
        return {}

    def get_work_ratings(self, work_key: str) -> WorkRatingsSummary | None:
        raise NotImplementedError

    def get_work_reading_log(self, work_key: str) -> WorkReadingLogSolrSummary | None:
        raise NotImplementedError

    def clear_cache(self):
        self.ia_cache.clear()


def get_all_trending_fields():
    for index in range(24):
        yield f"trending_score_hourly_{index}"
    for index in range(7):
        yield f"trending_score_daily_{index}"
    yield "trending_score_hourly_sum"
    yield "trending_z_score"


class ExternalDataProvider(DataProvider):
    """
    Only used for local env, this data provider fetches data using public OL apis
    """

    def __init__(self, ol_host: str):
        super().__init__()
        self.ol_host = ol_host

    def find_redirects(self, key: str):
        # NOT IMPLEMENTED
        return []

    def get_editions_of_work(self, work):
        resp = requests.get(f"http://{self.ol_host}{work['key']}/editions.json", params={"limit": 500}).json()
        if "next" in resp["links"]:
            logger.warning(f"Too many editions for {work['key']}")
        return resp["entries"]

    async def get_document(self, key: str):
        async with httpx2.AsyncClient() as client:
            response = await client.get(f"http://{self.ol_host}{key}.json")
            return response.json()


class DatabaseDataProvider(DataProvider):
    """
    This data provider assumes we are running in a full prod or local OL environment
    with database access.

    It uses the infogami site to fetch data directly from the database, as well as
    makes queries to solr for some data (like trending data) that is not in the database.
    """

    def __init__(
        self,
        site: Site | None = None,
        db: DB | None = None,
    ):
        """Test with
        import web; import infogami
        from openlibrary.config import load_config
        load_config('/openlibrary/config/openlibrary.yml')
        infogami._setup()
        from infogami import config
        """
        super().__init__()

        # cache for documents
        self.cache: dict[str, dict] = {}

        # cache for redirects
        self.redirect_cache: dict[str, list[str]] = {}

        self.edition_keys_of_works_cache: dict[str, list[str]] = {}

        self.covers_cache: dict[int, tuple[int, int] | None] = {}

        import infogami
        from infogami.utils import delegate

        # web.ctx might not be defined at this time -_-
        self.get_site = lambda: site or request_context.site.get()

        if not db:
            infogami._setup()
            delegate.fakeload()
            request_context.site.set(web.ctx.site)
            request_context.req_context.set(request_context.create_context_for_script())

            from openlibrary.core.db import get_db  # noqa: TID251

            self.db = get_db()
            covers_db_parameters = web.config.db_parameters | {"db": "coverstore"}
            self.covers_db = web.database(**covers_db_parameters)  # noqa: TID251
        else:
            self.db = db

    async def get_document(self, key):
        # logger.info("get_document %s", key)
        if key not in self.cache:
            await self.preload_documents([key])
        if key not in self.cache:
            logger.warning("NOT FOUND %s", key)
        return self.cache.get(key) or {"key": key, "type": {"key": "/type/delete"}}

    async def preload_documents(self, keys: Iterable[str]):
        keys2 = set(keys)
        # keys2.update(k for k in self.ia_redirect_cache.values() if k is not None)
        self.preload_documents0(keys2)
        self._preload_works()
        self._preload_authors()
        self._preload_tags()
        self._preload_editions()
        await self._preload_metadata_of_editions()
        self.preload_cover_dimensions()

        # for all works and authors, find redirects as they'll requested later
        keys3 = [k for k in self.cache if k.startswith(("/works/", "/authors/"))]
        self.preload_redirects(keys3)

    def preload_documents0(self, keys):
        keys = [k for k in keys if k not in self.cache]
        if not keys:
            return
        logger.info("preload_documents0 %s", keys)
        for chunk in web.group(keys, 100):
            docs = self.get_site().get_many(list(chunk))
            for doc in docs:
                self.cache[doc["key"]] = doc.dict()

    def _preload_works(self):
        """Preloads works for all editions in the cache."""
        keys = []
        for doc in self.cache.values():
            if doc and doc["type"]["key"] == "/type/edition" and doc.get("works"):
                keys.append(doc["works"][0]["key"])
        # print "preload_works, found keys", keys
        self.preload_documents0(keys)

    def _preload_editions(self):
        keys = []
        for doc in self.cache.values():
            if doc and doc["type"]["key"] == "/type/work":
                keys.append(doc["key"])
        self.preload_editions_of_works(keys)

    async def _preload_metadata_of_editions(self):
        identifiers = []
        for doc in self.cache.values():
            if doc and doc["type"]["key"] == "/type/edition" and doc.get("ocaid"):
                identifiers.append(doc["ocaid"])
                # source_records = doc.get("source_records", [])
                # identifiers.extend(r[len("ia:"):] for r in source_records if r.startswith("ia:"))
        await self.preload_metadata(identifiers)

    def _preload_authors(self):
        """Preloads authors for all works in the cache."""
        keys = []
        for doc in self.cache.values():
            if doc and doc["type"]["key"] == "/type/work" and doc.get("authors"):
                keys.extend(a["author"]["key"] for a in doc["authors"])
            if doc and doc["type"]["key"] == "/type/edition" and doc.get("authors"):
                keys.extend(a["key"] for a in doc["authors"])
        keys = list(set(keys))
        self.preload_documents0(keys)

        # Works can still reference merged (redirected) authors; preload the
        # targets so update_key can follow them without a query per author.
        for _ in range(MAX_REDIRECT_HOPS):
            keys = [loc for k in keys if (doc := self.cache.get(k)) and doc["type"]["key"] == "/type/redirect" and (loc := doc.get("location"))]
            if not keys:
                break
            self.preload_documents0(keys)

    def _preload_tags(self):
        """Preloads tags (genres, etc.) for all works in the cache."""
        keys = []
        for doc in self.cache.values():
            if doc and doc["type"]["key"] == "/type/work":
                for field in SUPPORTED_WORK_TAG_FIELDS:
                    keys.extend(normalize_tag(t)["key"] for t in doc.get(field, []))
        self.preload_documents0(list(set(keys)))

    def find_redirects(self, key):
        """Returns all the keys that are redirected to this."""
        self.preload_redirects([key])
        return self.redirect_cache[key]

    def preload_redirects(self, keys):
        keys = [k for k in keys if k not in self.redirect_cache]
        if not keys:
            return
        logger.info("preload_redirects %s", keys)
        for chunk in web.group(keys, 100):
            self._preload_redirects0(list(chunk))

    def _preload_redirects0(self, keys):
        query = {
            "type": "/type/redirect",
            "location": keys,
            "a:location": None,  # asking it to fill location in results
        }
        for k in keys:
            self.redirect_cache.setdefault(k, [])

        matches = self.get_site().things(query, details=True)
        for thing in matches:
            # we are trying to find documents that are redirecting to each of the given keys
            self.redirect_cache[thing.location].append(thing.key)

    @typing.override
    def get_cover_dimensions(self, cover_id: int):
        if cover_id in self.covers_cache:
            logger.debug("Cover dimensions cache hit")
            return self.covers_cache[cover_id]

        logger.debug("Cover dimensions cache miss")
        row = list(self.covers_db.query("SELECT width, height FROM cover WHERE id=$cover_id", vars={"cover_id": cover_id}))
        if not row:
            return None

        dimensions = row[0].width, row[0].height
        self.covers_cache[cover_id] = dimensions
        return dimensions

    @typing.override
    def preload_cover_dimensions(self):
        cover_ids = set()
        for doc in self.cache.values():
            if doc and doc.get("covers") and (cover_id := next((i for i in doc["covers"] if i != -1), None)):
                cover_ids.add(cover_id)
        cover_ids = [cid for cid in cover_ids if cid not in self.covers_cache]
        if not cover_ids:
            return

        result = self.covers_db.query(
            """
            SELECT id, width, height FROM cover
            WHERE id IN $cover_ids
        """,
            vars={"cover_ids": cover_ids},
        )
        for row in result:
            self.covers_cache[row.id] = (row.width, row.height)

    def get_editions_of_work(self, work):
        wkey = work["key"]
        self.preload_editions_of_works([wkey])
        edition_keys = self.edition_keys_of_works_cache.get(wkey, [])
        return [self.cache[k] for k in edition_keys]

    def preload_editions_of_works(self, work_keys: Iterable[str]):
        work_keys = [wkey for wkey in work_keys if wkey not in self.edition_keys_of_works_cache]
        if not work_keys:
            return
        logger.info("preload_editions_of_works %s ..", work_keys[:5])

        # Infobase doesn't has a way to do find editions of multiple works at once.
        # Using raw SQL to avoid making individual infobase queries, which is very
        # time consuming.
        q = """
            SELECT edition.key as edition_key, work.key as work_key
            FROM thing as edition, thing as work, edition_ref
            WHERE edition_ref.thing_id=edition.id
                AND edition_ref.value=work.id
                AND edition_ref.key_id=(
                    SELECT id FROM property
                    WHERE name='works' AND type=(SELECT id FROM thing WHERE key='/type/edition')
                )
                AND work.key in $keys
        """
        result = self.db.query(q, vars={"keys": work_keys})
        for row in result:
            self.edition_keys_of_works_cache.setdefault(row.work_key, []).append(row.edition_key)

        keys = [k for _keys in self.edition_keys_of_works_cache.values() for k in _keys]
        self.preload_documents0(keys)
        return

    @typing.override
    def get_work_ratings(self, work_key: str) -> WorkRatingsSummary | None:
        work_id = int(work_key[len("/works/OL") : -len("W")])
        return Ratings.get_work_ratings_summary_sync(work_id)

    @typing.override
    def get_work_reading_log(self, work_key: str) -> WorkReadingLogSolrSummary:
        work_id = extract_numeric_id_from_olid(work_key)
        counts = Bookshelves.get_work_summary_sync(work_id)
        return cast(
            WorkReadingLogSolrSummary,
            {
                "readinglog_count": sum(counts.values()),
                **{f"{shelf}_count": count for shelf, count in counts.items()},
            },
        )

    @typing.override
    async def get_trending_data(self, work_key: str) -> dict:
        response = await get_httpx_client().get(
            get_solr_base_url() + "/get",
            params={
                "id": work_key,
                "fl": ",".join(  # noqa: FLY002
                    (
                        "trending_score_hourly_sum",
                        "trending_score_hourly_*",
                        "trending_score_daily_*",
                        "trending_z_score",
                    )
                ),
            },
        )
        response.raise_for_status()
        solr_doc = response.json()["doc"] or {}

        return {field: solr_doc.get(field, 0) for field in get_all_trending_fields()}

    def clear_cache(self):
        super().clear_cache()
        self.cache.clear()
        self.redirect_cache.clear()
        self.edition_keys_of_works_cache.clear()
        self.covers_cache.clear()
