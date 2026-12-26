import hashlib
import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from types import MappingProxyType
from typing import Any, Literal, TypedDict, cast
from uuid import uuid4

import web

from infogami.infobase.utils import flatten
from openlibrary.core import cache
from openlibrary.core.async_db import connection, fetch_all, fetch_val
from openlibrary.i18n import gettext as _
from openlibrary.plugins.worksearch.schemes.works import WorkSearchScheme
from openlibrary.plugins.worksearch.search import get_solr
from openlibrary.utils.async_utils import async_bridge
from openlibrary.utils.dateutil import DATE_ONE_MONTH_AGO, DATE_ONE_WEEK_AGO, DAY_SECS, MINUTE_SECS
from openlibrary.utils.request_context import site

from . import db  # noqa: TID251

logger = logging.getLogger(__name__)

ReadingLogSort = Literal["created asc", "created desc", "title", "old", "rating", "want_to_read"]

YEAR_SHELF_QUERIES: MappingProxyType[ReadingLogSort, str] = MappingProxyType(
    {
        sort: (
            "SELECT b.work_id, b.created, b.edition_id FROM bookshelves_books b "
            "INNER JOIN bookshelves_events e ON b.work_id = e.work_id AND b.username = e.username "
            "WHERE b.username = %(username)s AND e.event_date LIKE %(checkin_year)s "
            f"ORDER BY b.created {direction}, b.work_id {direction}"
        )
        for sort, direction in cast(list[tuple[ReadingLogSort, str]], [("created asc", "ASC"), ("created desc", "DESC")])
    }
)

RATING_SORTED_SHELF_QUERY = (
    "SELECT b.work_id, b.created, b.edition_id FROM bookshelves_books b "
    "LEFT JOIN ratings r ON r.username = b.username AND r.work_id = b.work_id "
    "WHERE b.bookshelf_id = %(bookshelf_id)s AND b.username = %(username)s "
    "ORDER BY r.rating DESC NULLS LAST, b.created DESC, b.work_id DESC"
)


class ShelfOrderError(Exception):
    """Solr couldn't sort or filter a reading log shelf."""


class WorkReadingLogSummary(TypedDict):
    want_to_read: int
    currently_reading: int
    already_read: int
    stopped_reading: int


class Bookshelves(db.CommonExtras):
    TABLENAME = "bookshelves_books"
    PRIMARY_KEY = ("username", "work_id", "bookshelf_id")
    PRESET_BOOKSHELVES: MappingProxyType[str, int] = MappingProxyType({"Want to Read": 1, "Currently Reading": 2, "Already Read": 3, "Stopped Reading": 4})
    ALLOW_DELETE_ON_CONFLICT = True

    PRESET_BOOKSHELVES_JSON: MappingProxyType[str, int] = MappingProxyType({"want_to_read": 1, "currently_reading": 2, "already_read": 3, "stopped_reading": 4})

    SOLR_SORT_FIELDS: MappingProxyType[str, str | None] = MappingProxyType({"title": None, "old": "first_publish_year", "want_to_read": "want_to_read_count"})

    MAX_SOLR_ORDERED_SHELF_SIZE = 5000
    SHELF_ORDER_TTL = 10 * MINUTE_SECS
    READING_LOG_VERSION_TTL = DAY_SECS

    @classmethod
    def summary(cls):
        return {
            "total_books_logged": {
                "total": Bookshelves.total_books_logged(),
                "month": Bookshelves.total_books_logged(since=DATE_ONE_MONTH_AGO),
                "week": Bookshelves.total_books_logged(since=DATE_ONE_WEEK_AGO),
            },
            "total_users_logged": {
                "total": Bookshelves.total_unique_users(),
                "month": Bookshelves.total_unique_users(since=DATE_ONE_MONTH_AGO),
                "week": Bookshelves.total_unique_users(since=DATE_ONE_WEEK_AGO),
            },
        }

    @classmethod
    def total_books_logged(cls, shelf_ids: list[str] | None = None, since: date | None = None) -> int:
        """Returns (int) number of books logged across all Reading Log shelves (e.g. those
        specified in PRESET_BOOKSHELVES). One may alternatively specify a
        `list` of `shelf_ids` to isolate or span multiple
        shelves. `since` may be used to limit the result to those
        books logged since a specific date. Any python datetime.date
        type should work.

        :param shelf_ids: one or more bookshelf_id values, see also the default values
            specified in PRESET_BOOKSHELVES
        :param since: returns all logged books after date
        """

        oldb = db.get_db()
        query = "SELECT count(*) from bookshelves_books"
        if shelf_ids:
            query += " WHERE bookshelf_id IN ($shelf_ids)"
            if since:
                query += " AND created >= $since"
        elif since:
            query += " WHERE created >= $since"
        results = cast(
            tuple[int],
            oldb.query(query, vars={"since": since, "shelf_ids": shelf_ids}),
        )
        return results[0]

    @classmethod
    def total_unique_users(cls, since: date | None = None) -> int:
        """Returns the total number of unique users who have logged a
        book. `since` may be provided to only return the number of users after
        a certain datetime.date.
        """
        oldb = db.get_db()
        query = "select count(DISTINCT username) from bookshelves_books"
        if since:
            query += " WHERE created >= $since"
        results = cast(tuple[int], oldb.query(query, vars={"since": since}))
        return results[0]

    @classmethod
    def patrons_who_also_read(cls, work_id: str, limit: int = 15):
        oldb = db.get_db()
        query = "select DISTINCT username from bookshelves_books where work_id=$work_id AND bookshelf_id=3 limit $limit"
        results = oldb.query(query, vars={"work_id": work_id, "limit": limit})
        # get all patrons with public reading logs
        return [
            p
            for p in site.get().get_many([f"/people/{r.username}/preferences" for r in results])
            if p.dict().get("notifications", {}).get("public_readlog") == "yes"
        ]

    @classmethod
    async def most_logged_books(
        cls,
        shelf_ids: list[int] | None = None,
        limit: int = 10,
        since: date | None = None,
        page: int = 1,
        sort_by_count: bool = True,
        minimum: int = 0,
    ) -> list[dict]:
        """Returns a ranked list of work OLIDs (in the form of an integer --
        i.e. OL123W would be 123) which have been most logged by
        users. This query can be limited to specific shelf_ids (e.g. [1, 2]
        for "Want to Read" and "Currently Reading").
        """
        page = int(page or 1)
        offset = (page - 1) * limit
        query = f"""
            SELECT work_id, count(*) AS cnt
            FROM bookshelves_books
            WHERE
                {"bookshelf_id = ANY(%(shelf_ids)s)" if shelf_ids else "bookshelf_id IS NOT NULL"}
                {"AND created >= %(since)s" if since else ""}
            GROUP BY work_id {"HAVING COUNT(*) > %(minimum)s" if minimum else ""}
            {"ORDER BY cnt DESC" if sort_by_count else ""}
            LIMIT %(limit)s
            OFFSET %(offset)s
        """
        data = {
            "shelf_ids": shelf_ids,
            "limit": limit,
            "offset": offset,
            "since": since,
            "minimum": minimum,
        }

        return await fetch_all(query, data)

    @classmethod
    def most_logged_books_sync(
        cls,
        shelf_ids: list[int] | None = None,
        limit: int = 10,
        since: date | None = None,
        page: int = 1,
        sort_by_count: bool = True,
        minimum: int = 0,
    ) -> list[web.storage]:
        return [web.storage(row) for row in async_bridge.run(cls.most_logged_books(shelf_ids, limit, since, page, sort_by_count, minimum))]

    @staticmethod
    async def add_solr_works_async(readinglog_items, fields: Iterable[str] | None = None) -> None:
        """Given a list of readinglog_items, such as those returned by
        Bookshelves.most_logged_books, fetch the corresponding Open Library
        book records from solr with availability. This will add a 'work' key
        to each item in readinglog_items.
        """
        from openlibrary.core.lending import add_availability_async
        from openlibrary.plugins.worksearch.code import get_solr_works_async

        # This gives us a dict of all the works representing
        # the logged_books, keyed by work_id
        work_index = await get_solr_works_async(
            {f"/works/OL{i['work_id']}W" for i in readinglog_items},
            fields,
            editions=True,
            request_label="MOST_LOGGED_WORKS",
        )

        await add_availability_async([((w.get("editions") or {}).get("docs") or [None])[0] or w for w in work_index.values()])

        # Attach items from the work_index in the order
        # they are represented by the trending logged books
        for i, item in enumerate(readinglog_items):
            key = f"/works/OL{item['work_id']}W"
            if key in work_index:
                readinglog_items[i]["work"] = work_index[key]

    add_solr_works = staticmethod(async_bridge.wrap(add_solr_works_async))

    @classmethod
    def count_total_books_logged_by_user(cls, username: str, bookshelf_ids: list[str] | None = None) -> int:
        """Counts the (int) total number of books logged by this `username`,
        with the option of limiting the count to specific bookshelves
        by `bookshelf_id`
        """
        return sum(cls.count_total_books_logged_by_user_per_shelf_sync(username, bookshelf_ids=bookshelf_ids).values())

    @classmethod
    async def count_user_books_on_shelf(
        cls,
        username: str,
        bookshelf_id: int,
    ) -> int:
        return await fetch_val(
            "SELECT count(*) FROM bookshelves_books WHERE bookshelf_id = %(bookshelf_id)s AND username = %(username)s",
            {"bookshelf_id": bookshelf_id, "username": username},
        )

    @classmethod
    async def count_total_books_logged_by_user_per_shelf(cls, username: str, bookshelf_ids: list[str] | None = None) -> dict[int, int]:
        """Returns a dict mapping the specified user's bookshelves_ids to the
        number of number of books logged per each shelf, i.e. {bookshelf_id:
        count}. By default, we limit bookshelf_ids to those in PRESET_BOOKSHELVES

        TODO: add `since` to fetch books logged after a certain
        date. Useful for following/subscribing-to users and being
        notified of books they log. Also add to
        count_total_books_logged_by_user
        """
        query = (
            "SELECT bookshelf_id, count(*) AS count FROM bookshelves_books "
            "WHERE bookshelf_id = ANY(%(bookshelf_ids)s) AND username = %(username)s GROUP BY bookshelf_id"
        )
        rows = await fetch_all(
            query,
            {
                "username": username,
                "bookshelf_ids": [int(shelf_id) for shelf_id in (bookshelf_ids or cls.PRESET_BOOKSHELVES.values())],
            },
        )
        return {row["bookshelf_id"]: row["count"] for row in rows}

    @classmethod
    def count_total_books_logged_by_user_per_shelf_sync(cls, username: str, bookshelf_ids: list[str] | None = None) -> dict[int, int]:
        return async_bridge.run(cls.count_total_books_logged_by_user_per_shelf(username, bookshelf_ids))

    # Iterates through a list of solr docs, and for all items with a 'logged edition'
    # it will remove an item with the matching edition key from the list, and add it to
    # doc["editions"]["docs"]
    @classmethod
    def link_editions_to_works(cls, solr_docs: list[web.storage]):
        """
        :param solr_docs: Solr work/edition docs, augmented with reading log data
        """
        linked_docs: list[web.storage] = []
        editions_to_work_doc = {}
        # adds works to linked_docs, recording their edition key and index in docs_dict if present.
        for doc in solr_docs:
            if doc["key"].startswith("/works"):
                linked_docs.append(doc)
                if doc.get("logged_edition"):
                    editions_to_work_doc.update({doc["logged_edition"]: doc})
        # Attaches editions to the works, in second loop-- in case of misperformed order.
        for edition in solr_docs:
            if edition["key"].startswith("/books/"):
                if work_doc := editions_to_work_doc.get(edition["key"]):
                    work_doc.editions = [edition]
                else:
                    # raise error no matching work found
                    logger.error("Error: No work found for edition %s" % edition["key"])
        return linked_docs

    @classmethod
    async def add_storage_items_for_redirects(cls, reading_log_keys, solr_docs: list[web.Storage]):
        """
        Use reading_log_keys to fill in missing redirected items in the
        the solr_docs query results.

        Solr won't return matches for work keys that have been redirected. Because
        we use Solr to build the lists of storage items that ultimately gets passed
        to the templates, redirected items returned from the reading log DB will
        'disappear' when not returned by Solr. This remedies that by filling in
        dummy works, albeit with the correct work_id.
        """

        from openlibrary.plugins.worksearch.code import run_solr_query_async

        fetched_keys = {doc["key"] for doc in solr_docs}
        missing_keys = {work for (work, _) in reading_log_keys} - fetched_keys

        """
        Provides a proper 1-to-1 connection between work keys and edition keys; needed, in order to fill in the appropriate 'logged_edition' data
        for the correctly pulled work later on, as well as to correctly update the post-redirect version back to the pre_redirect key.
        Without this step, processes may error due to the 'post-redirect key' not actually existing within a user's reading log.
        """
        work_to_edition_keys = {work: edition for (work, edition) in reading_log_keys if edition}
        edition_to_work_keys = {edition: work for (work, edition) in reading_log_keys if edition}

        # Here, we add in dummied works for situations in which there is no edition key present, yet the work key accesses a redirect.
        # Ideally, this will be rare, as there's no way to access the relevant information through Solr.
        for key in missing_keys.copy():
            if not work_to_edition_keys.get(key):
                missing_keys.remove(key)
                solr_docs.append(web.storage({"key": key, "title": ""}))

        edition_keys_to_query = [work_to_edition_keys[key].split("/")[2] for key in missing_keys]
        if not edition_keys_to_query:
            return

        # {!terms f=edition_key} uses Solr's TermsQuery, which avoids the
        # maxBooleanClauses limit an OR-joined query hits at large key counts.
        fq = "{!terms f=edition_key}" + ",".join(edition_keys_to_query)

        solr_resp = await run_solr_query_async(
            scheme=WorkSearchScheme(),
            param={"q": "*:*"},
            rows=len(edition_keys_to_query),
            fields=list(WorkSearchScheme.default_fetched_fields | {"subject", "person", "place", "time", "edition_key"}),
            facet=False,
            extra_params=[("fq", fq)],
            request_label="READING_LOG_REDIRECTS",
        )

        """
        Now, we add the correct 'logged_edition' information to each document retrieved by the query, and substitute the work_key in
        each doc for the original one.
        """
        for doc in solr_resp.docs:
            for edition_key in doc["edition_key"]:
                if pre_redirect_key := edition_to_work_keys.get("/books/%s" % edition_key):
                    doc["key"] = pre_redirect_key
                    doc["logged_edition"] = work_to_edition_keys.get(pre_redirect_key)
                    solr_docs.append(web.storage(doc))
                    break

    @classmethod
    def add_storage_items_for_deletes(cls, reading_log_keys, solr_docs: list[web.Storage]):
        missing = {w for w, e in reading_log_keys} - {doc["key"] for doc in solr_docs}
        # Get them from the DB
        missing_docs = site.get().get_many(list(missing))

        # Push some dummy books
        for doc in missing_docs:
            if doc.type.key == "/type/delete":
                solr_docs.append(
                    web.storage(
                        {
                            "key": doc.key,
                            "title": _("[Record deleted]"),
                        }
                    )
                )
            else:
                # Should never happen?
                logger.warning(f"Missing item in Solr: {doc.key}")
                solr_docs.append(
                    web.storage(
                        {
                            "key": doc.key,
                            "title": doc.key,
                        }
                    )
                )

    @classmethod
    def update_work_id(cls, current_work_id, new_work_id, _test=False):
        """
        Move a merged work's rows to `new_work_id`. A patron who already has the new
        work on a preset shelf keeps that shelf. The primary key includes the shelf,
        so rows on different shelves would not conflict and both would be kept.
        """
        oldb = db.get_db()
        with oldb.transaction() as t:
            rows_deleted = oldb.delete(
                cls.TABLENAME,
                where=(
                    "work_id=$current_work_id AND bookshelf_id IN $shelf_ids AND username IN "
                    f"(SELECT username FROM {cls.TABLENAME} WHERE work_id=$new_work_id AND bookshelf_id IN $shelf_ids)"
                ),
                vars={
                    "current_work_id": current_work_id,
                    "new_work_id": new_work_id,
                    "shelf_ids": list(cls.PRESET_BOOKSHELVES.values()),
                },
            )
            summary = super().update_work_id(current_work_id, new_work_id, _test=_test)
            if _test:
                t.rollback()
        summary["rows_deleted"] += rows_deleted
        return summary

    @staticmethod
    def _reading_log_version_key(username: str) -> str:
        return "bookshelves.reading_log_version." + hashlib.md5(username.encode()).hexdigest()

    @classmethod
    def reading_log_changed(cls, username: str) -> None:
        """
        Make every cached shelf order of `username` out of date. Call it once the
        change has committed, or a page built in between could cache the old shelf
        under the new version. Work merges (CommonExtras.update_work_id) don't call
        this; affected shelves catch up when their order expires (SHELF_ORDER_TTL).
        Async code calls it through ``cache.in_shared_cache``.
        """
        cache.shared_cache().set(cls._reading_log_version_key(username), uuid4().hex, expires=cls.READING_LOG_VERSION_TTL)

    @classmethod
    def reading_log_version(cls, username: str) -> str:
        """Public name for the version, for caches kept outside this class (the home page's reader section)."""
        return cls._reading_log_version(username)

    @classmethod
    def _reading_log_version(cls, username: str) -> str:
        """
        The version of `username`'s reading log that cached shelf orders are keyed
        on. When the shared cache has none, a new random one is stored, so a version that
        was evicted never comes back and serves the orders cached under it.
        """
        mc = cache.shared_cache()
        key = cls._reading_log_version_key(username)
        if version := mc.get(key):
            return version
        fresh = uuid4().hex
        mc.add(key, fresh, expires=cls.READING_LOG_VERSION_TTL)
        return mc.get(key) or fresh

    @classmethod
    async def get_shelf_order(cls, username: str, bookshelf_id: int, sort: ReadingLogSort, fq: list[str]) -> list[int] | None:
        """
        Get the work IDs of every book on a shelf in `sort` order, keeping only the
        books that match the Solr filters `fq`. Sorting by a Solr field puts books
        without a value for that field, or not in Solr, last, newest added first.

        The order is cached for a few minutes and each page of the shelf is a slice
        of it, so the shelf goes to Solr once rather than on every page, and pages
        don't repeat or skip books. The cache key holds the patron's reading log
        version, which every change to their shelves or ratings replaces, so the
        first page view after a change builds a new order.
        Returns None if Solr fails.
        """
        from openlibrary.plugins.worksearch.code import run_solr_query_async

        async def get_solr_keys(work_keys: list[str], filters: list[str], solr_sort: str | None = None) -> list[str]:
            """Get the keys of the works in `work_keys` that match `filters`, in `solr_sort` order."""
            if not work_keys:
                return []
            solr_resp = await run_solr_query_async(
                scheme=WorkSearchScheme(),
                param={"q": "*:*"},
                rows=len(work_keys),
                sort=solr_sort,
                fields=["key"],
                facet=False,
                spellcheck_count=0,
                extra_params=[("fq", "{!terms f=key}" + ",".join(work_keys)), *(("fq", f) for f in filters)],
                request_label="READING_LOG_SORT",
            )
            if solr_resp.error or solr_resp.num_found is None:
                raise ShelfOrderError(solr_resp.error or "no response from Solr")
            # A timeAllowed cutoff returns a normal-looking response with only some docs.
            if solr_resp.raw_resp.get("responseHeader", {}).get("partialResults"):
                raise ShelfOrderError("partial results from Solr")
            return [doc["key"] for doc in solr_resp.docs]

        async def build_order() -> list[int]:
            if sort == "rating":
                query = RATING_SORTED_SHELF_QUERY
            else:
                direction = "ASC" if sort == "created asc" else "DESC"
                query = (
                    "SELECT work_id FROM bookshelves_books WHERE bookshelf_id = %(bookshelf_id)s AND username = %(username)s "
                    f"ORDER BY created {direction}, work_id {direction}"
                )
            rows = await fetch_all(query, {"username": username, "bookshelf_id": bookshelf_id})
            work_ids = {f"/works/OL{row['work_id']}W": row["work_id"] for row in rows}
            work_keys = list(work_ids)
            if fq:
                matching = set(await get_solr_keys(work_keys, fq))
                work_keys = [key for key in work_keys if key in matching]
            if sort in cls.SOLR_SORT_FIELDS:
                field = cls.SOLR_SORT_FIELDS[sort]
                sorted_keys = await get_solr_keys(work_keys, [f"{field}:[* TO *]"] if field else [], f"{sort},key")
                in_sorted = set(sorted_keys)
                work_keys = sorted_keys + [key for key in work_keys if key not in in_sorted]
            return [work_ids[key] for key in work_keys]

        version = await cache.in_shared_cache(lambda: cls._reading_log_version(username))
        cache_key = "bookshelves.shelf_order." + hashlib.md5(json.dumps([username, bookshelf_id, sort, fq, version]).encode()).hexdigest()
        mc = cache.shared_cache()
        if (order := await cache.in_shared_cache(lambda: mc.get(cache_key))) is not None:
            return order
        try:
            order = await build_order()
        except ShelfOrderError as e:
            logger.error(f"Reading log sort {sort!r} with filters {fq} failed: {e}")
            return None
        await cache.in_shared_cache(lambda: mc.set(cache_key, order, expires=cls.SHELF_ORDER_TTL))
        return order

    @classmethod
    async def get_users_logged_books(
        cls,
        username: str,
        bookshelf_id: int = 0,
        limit: int = 100,
        page: int = 1,  # Not zero-based counting!
        sort: ReadingLogSort = "created desc",
        checkin_year: int | None = None,
        q: str = "",
        fq: list[str] | None = None,
    ) -> Any:  # Circular imports prevent type hinting LoggedBooksData
        """
        Returns LoggedBooksData containing Reading Log database records for books that
        the user has logged. Also allows filtering/searching the reading log shelves,
        and sorting reading log shelves (when not searching).

        The returned records ultimately come from Solr so that, as much as possible,
        these query results may be used by anything relying on logged book data.

        :param username: who logged this book
        :param bookshelf_id: the ID of the bookshelf, see: PRESET_BOOKSHELVES.
            If bookshelf_id is None, return books from all bookshelves.
        :param q: an optional query string to filter the results.
        """
        from openlibrary.core.models import LoggedBooksData
        from openlibrary.plugins.worksearch.code import run_solr_query_async

        shelf_totals = await cls.count_total_books_logged_by_user_per_shelf(username)
        can_order_with_solr = bool(bookshelf_id) and shelf_totals.get(bookshelf_id, 0) <= cls.MAX_SOLR_ORDERED_SHELF_SIZE
        page = int(page or 1)
        offset = limit * (page - 1)
        query_params: dict[str, str | int | list[int] | None] = {
            "username": username,
            "limit": limit,
            "offset": offset,
            "bookshelf_id": bookshelf_id,
            "checkin_year": f"{checkin_year}%",
        }

        @dataclass
        class ReadingLogItem:
            """Holds the datetime a book was logged and the edition ID."""

            logged_date: datetime
            edition_id: str

        def add_reading_log_data(reading_log_books: list[dict], solr_docs: list[web.storage]):
            """
            Adds data from ReadingLogItem to the Solr responses so they have the logged
            date and edition ID.
            """
            # Create a mapping of work keys to ReadingLogItem from the reading log DB.
            reading_log_store: dict[str, ReadingLogItem] = {
                f"/works/OL{book['work_id']}W": ReadingLogItem(
                    logged_date=book["created"],
                    edition_id=(f"/books/OL{book['edition_id']}M" if book["edition_id"] is not None else ""),
                )
                for book in reading_log_books
            }

            # Insert {logged_edition} if present and {logged_date} into the Solr work.
            # These dates are not used for sort-by-added-date. The DB handles that.
            # Currently only used in JSON requests.
            for doc in solr_docs:
                if reading_log_record := reading_log_store.get(doc.key):
                    doc.logged_date = reading_log_record.logged_date
                    doc.logged_edition = reading_log_record.edition_id

            return solr_docs

        async def get_filtered_reading_log_books(
            q: str,
            query_params: dict[str, str | int | list[int] | None],
            fq: list[str] | None = None,
        ) -> LoggedBooksData:
            """
            Filter reading log books based an a query and return LoggedBooksData.
            The results are in Solr's order (by relevance, when searching), not sorted.

            The reading log DB alone has access to who logged which book to their
            reading log, so we need to get work IDs and logged info from there, query
            Solr for more complete book information, and then put the logged info into
            the Solr response.
            """
            # Filtering by query needs all of a user's added works from the reading
            # log DB, not just a page of them. The logged work IDs are used to query
            # Solr, which searches for matches related to those work IDs.
            query = (
                YEAR_SHELF_QUERIES["created desc"]
                if checkin_year
                else "SELECT work_id, created, edition_id FROM bookshelves_books WHERE bookshelf_id = %(bookshelf_id)s AND username = %(username)s"
            )

            reading_log_books = await fetch_all(query, query_params)

            work_to_edition_keys = {"/works/OL%sW" % i["work_id"]: "/books/OL%sM" % i["edition_id"] for i in reading_log_books}

            # {!terms f=key} uses Solr's TermsQuery which is O(n) vs BooleanQuery's
            # O(n log n) rewriting at 20k+ clauses. Keys are "/works/OL{n}W" — no commas.
            filter_query = "{!terms f=key}" + ",".join(work_to_edition_keys)

            solr_resp = await run_solr_query_async(
                scheme=WorkSearchScheme(),
                param={"q": q or "*:*"},
                offset=query_params["offset"],
                rows=limit,
                facet=False,
                extra_params=[
                    # These must be in fq to avoid user-query sanitization
                    ("fq", filter_query),
                    *[("fq", f) for f in (fq or [])],
                ],
                request_label="READING_LOG_SEARCH",
            )
            total_results = solr_resp.num_found or 0
            solr_docs = solr_resp.docs
            edition_data = await get_solr().get_many_async(
                [work_to_edition_keys[work["key"]] for work in solr_resp.docs],
                fields=WorkSearchScheme.default_fetched_fields | {"subject", "person", "place", "time", "edition_key"},
                request_label="READING_LOG_EDITIONS",
            )

            solr_docs.extend(edition_data)

            # Downstream many things expect a list of web.storage docs.
            solr_docs = [web.storage(doc) for doc in solr_resp.docs]
            solr_docs = add_reading_log_data(reading_log_books, solr_docs)
            solr_docs = cls.link_editions_to_works(solr_docs)

            return LoggedBooksData(
                username=username,
                q=q,
                page_size=limit,
                total_results=total_results,
                shelf_totals=shelf_totals,
                docs=solr_docs,
            )

        async def get_sorted_reading_log_books(
            query_params: dict[str, str | int | list[int] | None],
            sort: ReadingLogSort,
            checkin_year: int | None,
            fq: list[str] | None,
        ):
            """
            Get a page of sorted books from the reading log, keeping only the books
            that match the Solr filters `fq`, if given. This does not work with
            searching the reading log.

            The reading log DB alone has access to who logged which book to their
            reading log, so we need to get work IDs and logged info from there, query
            Solr for more complete book information, and then put the logged info into
            the Solr response.
            """
            total_results = shelf_totals.get(bookshelf_id, 0)
            page_ids: list[int] | None = None
            if (checkin_year and sort not in YEAR_SHELF_QUERIES) or (sort in cls.SOLR_SORT_FIELDS and not can_order_with_solr):
                sort = "created desc"
            elif not checkin_year and (fq or sort in cls.SOLR_SORT_FIELDS):
                if (order := await cls.get_shelf_order(username, bookshelf_id, sort, fq or [])) is not None:
                    page_ids = order[offset : offset + limit]
                    if fq:
                        total_results = len(order)
                elif fq:
                    return await get_filtered_reading_log_books(q=q, query_params=query_params, fq=fq)
                else:
                    sort = "created desc"

            if checkin_year:
                query = YEAR_SHELF_QUERIES[sort]
            elif page_ids is not None:
                query = (
                    "SELECT work_id, created, edition_id FROM bookshelves_books WHERE "
                    "bookshelf_id = %(bookshelf_id)s AND username = %(username)s AND work_id = ANY(%(work_ids)s)"
                )
                query_params["work_ids"] = page_ids
            elif sort == "rating":
                query = RATING_SORTED_SHELF_QUERY + " LIMIT %(limit)s OFFSET %(offset)s"
            else:
                query = (
                    "SELECT work_id, created, edition_id FROM bookshelves_books WHERE "
                    "bookshelf_id = %(bookshelf_id)s AND username = %(username)s "
                    f"ORDER BY created {'DESC' if sort == 'created desc' else 'ASC'}, work_id {'DESC' if sort == 'created desc' else 'ASC'} "
                    "LIMIT %(limit)s OFFSET %(offset)s"
                )

            if not bookshelf_id:
                query = "SELECT work_id, created, edition_id FROM bookshelves_books WHERE username = %(username)s"
                # XXX Removing limit, offset, etc from data looks like a bug
                # unrelated / not fixing in this PR.
                query_params = {"username": username}
            reading_log_books = await fetch_all(query, query_params)

            if page_ids is not None:
                books_by_id = {book["work_id"]: book for book in reading_log_books}
                reading_log_books = [books_by_id[work_id] for work_id in page_ids if work_id in books_by_id]

            reading_log_keys = [
                (["/works/OL%sW" % i["work_id"], "/books/OL%sM" % i["edition_id"]] if i["edition_id"] else ["/works/OL%sW" % i["work_id"], ""])
                for i in reading_log_books
            ]

            solr_docs = await get_solr().get_many_async(
                [key for key in flatten(reading_log_keys) if key],
                fields=WorkSearchScheme.default_fetched_fields | {"subject", "person", "place", "time", "edition_key"},
                request_label="READING_LOG_DOCS",
            )

            await cls.add_storage_items_for_redirects(reading_log_keys, solr_docs)
            if len(solr_docs) < len(reading_log_keys):
                cls.add_storage_items_for_deletes(reading_log_keys, solr_docs)

            solr_docs = add_reading_log_data(reading_log_books, solr_docs)
            solr_docs = cls.link_editions_to_works(solr_docs)

            return LoggedBooksData(
                username=username,
                q=q,
                page_size=limit,
                total_results=total_results,
                shelf_totals=shelf_totals,
                docs=solr_docs,
                sort=sort,
            )

        if q or (fq and (checkin_year or not can_order_with_solr)):
            return await get_filtered_reading_log_books(
                q=q,
                query_params=query_params,
                fq=fq,
            )
        else:
            return await get_sorted_reading_log_books(query_params=query_params, sort=sort, checkin_year=checkin_year, fq=fq)

    @classmethod
    def iterate_users_logged_books(cls, username: str) -> Iterable[dict]:
        """
        Heavy users will have long lists of books which consume lots of memory and
        cause performance issues.  So, instead of creating a big list, let's repeatedly
        get small lists like get_users_logged_books() and yield one book at a time.
        """
        if not username or not isinstance(username, str):
            raise ValueError(f"username must be a string, not {username}.")
        oldb = db.get_db()
        block = 0
        LIMIT = 100  # Is there an ideal block size?!?

        def get_a_block_of_books() -> list:
            data = {"username": username, "limit": LIMIT, "offset": LIMIT * block}
            query = "SELECT * from bookshelves_books WHERE username=$username ORDER BY created DESC LIMIT $limit OFFSET $offset"
            return list(oldb.query(query, vars=data))

        while books := get_a_block_of_books():
            block += 1
            yield from books

    @classmethod
    async def get_recently_logged_books(
        cls,
        shelf_ids: list[int] | None = None,
        limit: int = 50,
        page: int = 1,
    ) -> list[dict]:
        page = int(page or 1)
        data = {
            "shelf_ids": shelf_ids,
            "limit": limit,
            "offset": limit * (page - 1),
        }
        where = "WHERE bookshelf_id = ANY(%(shelf_ids)s)" if shelf_ids else ""
        query = f"SELECT * FROM bookshelves_books {where} ORDER BY updated DESC LIMIT %(limit)s OFFSET %(offset)s"
        return await fetch_all(query, data)

    @classmethod
    async def get_users_read_status_of_work(cls, username: str, work_id: str | int) -> int | None:
        """Return a user's reading-log shelf for a work, if present."""
        query = "SELECT bookshelf_id FROM bookshelves_books WHERE bookshelf_id = ANY(%(bookshelf_ids)s) AND username = %(username)s AND work_id = %(work_id)s"
        return await fetch_val(
            query,
            {"bookshelf_ids": list(cls.PRESET_BOOKSHELVES.values()), "username": username, "work_id": int(work_id)},
        )

    @classmethod
    def get_users_read_status_of_work_sync(cls, username: str, work_id: str | int) -> int | None:
        return async_bridge.run(cls.get_users_read_status_of_work(username, work_id))

    @classmethod
    async def user_has_read_work(cls, username: str, work_id: str) -> bool:
        user_read_status = await cls.get_users_read_status_of_work(username, work_id)
        return user_read_status == cls.PRESET_BOOKSHELVES["Already Read"]

    @classmethod
    async def get_users_read_status_of_works(cls, username: str, work_ids: list[int]) -> list[dict]:
        if not work_ids:
            return []
        query = "SELECT work_id, bookshelf_id FROM bookshelves_books WHERE username = %(username)s AND work_id = ANY(%(work_ids)s)"
        return await fetch_all(query, {"username": username, "work_ids": work_ids})

    @classmethod
    async def add(cls, username: str, bookshelf_id: str, work_id: str, edition_id=None) -> int:
        """Adds a book with `work_id` to user's bookshelf designated by
        `bookshelf_id`"""
        work_id = int(work_id)  # type: ignore
        bookshelf_id = int(bookshelf_id)  # type: ignore
        params = {
            "work_id": work_id,
            "username": username,
            "bookshelf_id": bookshelf_id,
            "edition_id": edition_id,
            "preset_bookshelf_ids": list(cls.PRESET_BOOKSHELVES.values()),
        }
        async with connection() as conn:
            # Serialize first-time adds too: row locks alone cannot protect a missing row.
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%(username)s), %(work_id)s)",
                {"username": username, "work_id": work_id},
            )
            # Past work merges left some patrons with a work on several preset shelves. Moving
            # them all to one shelf would break the primary key, so keep only the oldest.
            await conn.execute(
                f"DELETE FROM {cls.TABLENAME} WHERE work_id = %(work_id)s AND username = %(username)s "
                "AND bookshelf_id = ANY(%(preset_bookshelf_ids)s) AND bookshelf_id != ("
                f"SELECT bookshelf_id FROM {cls.TABLENAME} WHERE work_id = %(work_id)s AND username = %(username)s "
                "AND bookshelf_id = ANY(%(preset_bookshelf_ids)s) ORDER BY created, bookshelf_id LIMIT 1)",
                params,
            )
            update = await conn.execute(
                f"UPDATE {cls.TABLENAME} SET bookshelf_id = %(bookshelf_id)s, edition_id = %(edition_id)s "
                "WHERE work_id = %(work_id)s AND username = %(username)s "
                "AND bookshelf_id = ANY(%(preset_bookshelf_ids)s)",
                params,
            )
            if not (rowcount := update.rowcount):
                insert = await conn.execute(
                    f"INSERT INTO {cls.TABLENAME} (username, bookshelf_id, work_id, edition_id) "
                    "VALUES (%(username)s, %(bookshelf_id)s, %(work_id)s, %(edition_id)s) "
                    "ON CONFLICT (username, work_id, bookshelf_id) DO UPDATE SET edition_id = EXCLUDED.edition_id",
                    params,
                )
                rowcount = insert.rowcount
        await cache.in_shared_cache(lambda: cls.reading_log_changed(username))
        return rowcount

    @classmethod
    async def remove(cls, username: str, work_id: str, bookshelf_id: str | None = None) -> int | None:
        params: dict[str, Any] = {"username": username, "work_id": int(work_id)}
        shelf_filter = ""
        if bookshelf_id:
            # A work belongs on one preset shelf, but past work merges left some on several: clear them all.
            preset_ids = list(cls.PRESET_BOOKSHELVES.values())
            shelf_filter = " AND bookshelf_id = ANY(%(bookshelf_ids)s)"
            params["bookshelf_ids"] = preset_ids if int(bookshelf_id) in preset_ids else [int(bookshelf_id)]
        async with connection() as conn:
            deleted = await conn.execute(
                f"DELETE FROM {cls.TABLENAME} WHERE work_id = %(work_id)s AND username = %(username)s{shelf_filter}",
                params,
            )
            await conn.execute(
                "DELETE FROM bookshelves_events WHERE username = %(username)s AND work_id = %(work_id)s",
                {"username": username, "work_id": int(work_id)},
            )
        await cache.in_shared_cache(lambda: cls.reading_log_changed(username))
        return deleted.rowcount or None

    @classmethod
    async def most_logged_editions(cls, limit: int) -> list[dict]:
        """The editions most often named when a book is shelved, as ``edition_id``, ``work_id`` and ``readers``. Scans the whole table."""
        query = (
            f"SELECT edition_id, work_id, count(*) AS readers FROM {cls.TABLENAME} "
            "WHERE edition_id IS NOT NULL GROUP BY edition_id, work_id ORDER BY readers DESC LIMIT %(limit)s"
        )
        return await fetch_all(query, {"limit": limit})

    @classmethod
    def most_logged_editions_sync(cls, limit: int) -> list[dict]:
        return async_bridge.run(cls.most_logged_editions(limit))

    @classmethod
    async def get_num_users_by_bookshelf_by_work_id(cls, work_id: str) -> dict[int, int]:
        query = f"SELECT bookshelf_id, count(*) AS user_count FROM {cls.TABLENAME} WHERE work_id = %(work_id)s GROUP BY bookshelf_id"
        rows = await fetch_all(query, {"work_id": int(work_id)})
        return {row["bookshelf_id"]: row["user_count"] for row in rows}

    @classmethod
    def get_num_users_by_bookshelf_by_work_id_sync(cls, work_id: str) -> dict[int, int]:
        return async_bridge.run(cls.get_num_users_by_bookshelf_by_work_id(work_id))

    @classmethod
    async def get_work_summary(cls, work_id: str) -> WorkReadingLogSummary:
        shelf_id_to_count = await cls.get_num_users_by_bookshelf_by_work_id(work_id)

        result = {}
        for shelf_name, shelf_id in cls.PRESET_BOOKSHELVES_JSON.items():
            result[shelf_name] = shelf_id_to_count.get(shelf_id, 0)

        return cast(WorkReadingLogSummary, result)

    @classmethod
    def get_work_summary_sync(cls, work_id: str) -> WorkReadingLogSummary:
        return async_bridge.run(cls.get_work_summary(work_id))

    @classmethod
    def get_works_shelves(cls, work_id: str, lazy: bool = False):
        """Bookshelves this work is on"""
        oldb = db.get_db()
        query = f"SELECT * from {cls.TABLENAME} where work_id=$work_id"
        try:
            result = oldb.query(query, vars={"work_id": work_id})
            return result if lazy else list(result)
        except Exception:
            return None

    @classmethod
    def user_with_most_books(cls) -> list:
        """
        Which super patrons have the most books logged?

        SELECT username, count(*) AS counted from bookshelves_books
          WHERE bookshelf_id=ANY('{1,2,3,4}'::int[]) GROUP BY username
            ORDER BY counted DESC, username LIMIT 10
        """
        oldb = db.get_db()
        _bookshelf_ids = ",".join([str(x) for x in cls.PRESET_BOOKSHELVES.values()])
        query = (
            "SELECT username, count(*) AS counted "
            "FROM bookshelves_books WHERE "
            "bookshelf_id=ANY('{" + _bookshelf_ids + "}'::int[]) "
            "GROUP BY username "
            "ORDER BY counted DESC, username LIMIT 100"
        )
        result = oldb.query(query)
        return list(result)

    @classmethod
    def calc_reading_log_counts(cls) -> dict[str, dict[str, int]]:
        def normalize_shelf_name(shelf_name: str) -> str:
            return shelf_name.lower().replace(" ", "_")

        results = {}
        oldb = db.get_db()
        total_books_logged_query = """
            select count(bb.bookshelf_id) as cnt,
                   b.name as bookshelf_name
            from bookshelves b
            left join bookshelves_books bb
                on bb.bookshelf_id = b.id
                and bb.created >= date_trunc('hour', now() - interval '1 hour')
                and bb.created <  date_trunc('hour', now())
            group by b.id, b.name
            order by b.id;
        """
        totals = oldb.query(total_books_logged_query)
        results["reading_logs"] = {normalize_shelf_name(i.bookshelf_name): i.cnt for i in totals}

        distinct_readers_logging_query = """
            select count(distinct bb.username) as cnt,
                b.name as bookshelf_name
            from bookshelves b
            left join bookshelves_books bb
                on bb.bookshelf_id = b.id
                and bb.created >= date_trunc('hour', now() - interval '1 hour')
                and bb.created <  date_trunc('hour', now())
            group by b.id, b.name
            order by b.id;
        """
        distinct_totals = oldb.query(distinct_readers_logging_query)
        results["distinct_reading_logs"] = {normalize_shelf_name(i.bookshelf_name): i.cnt for i in distinct_totals}

        return results
