import datetime as dt
import json
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal, TypedDict

from psycopg.types.json import Json

if TYPE_CHECKING:
    from psycopg import AsyncConnection

from infogami.utils.view import public
from openlibrary.core import cache
from openlibrary.core.async_db import connection, fetch_all, fetch_one, fetch_val
from openlibrary.i18n import gettext as _
from openlibrary.utils import dateutil
from openlibrary.utils.async_utils import async_bridge

from . import db  # noqa: TID251


def get_status_for_view(status_code: int) -> str:
    """Returns localized status string that corresponds with the given status code."""
    if status_code == CommunityEditsQueue.STATUS["DECLINED"]:
        return _("Declined")
    if status_code == CommunityEditsQueue.STATUS["PENDING"]:
        return _("Pending")
    if status_code == CommunityEditsQueue.STATUS["MERGED"]:
        return _("Merged")
    return _("Unknown")


def rewrite_comment_usernames(comments: dict | None, old_username: str, new_username: str) -> tuple[dict | None, int]:
    """Reattribute each comment authored by ``old_username`` to ``new_username``.

    Mutates and returns the ``{"comments": [...]}`` blob and the number of
    individual comments changed.
    """
    if not comments:
        return comments, 0
    items = comments.get("comments")
    if not isinstance(items, list):
        return comments, 0
    changed = 0
    for comment in items:
        if isinstance(comment, dict) and comment.get("username") == old_username:
            comment["username"] = new_username
            changed += 1
    return comments, changed


async def reattribute_comment_usernames(conn: AsyncConnection[Any], old_username: str, new_username: str) -> int:
    """Rewrite comment authorships in ``community_edits_queue`` on ``conn``.

    Runs on the caller's connection so it can join a larger transaction (the
    atomic rename) or stand alone (anonymize). Returns the number of rows whose
    ``comments`` blob changed.
    """
    # Only rows whose comments member is a JSON array (so a legacy/malformed blob
    # can't make the rewrite error out) and whose text contains the old name at
    # all -- the LIKE is a cheap prefilter to skip a full scan; the exact
    # per-comment match still happens in Python, so an over-match is harmless.
    cursor = await conn.execute(
        "SELECT id, comments FROM community_edits_queue WHERE json_typeof(comments -> 'comments') = 'array' AND comments::text LIKE %(like)s",
        {"like": f"%{old_username}%"},
    )
    changed = 0
    for row in await cursor.fetchall():
        comments, n = rewrite_comment_usernames(row["comments"], old_username, new_username)
        if n:
            await conn.execute(
                "UPDATE community_edits_queue SET comments = %(comments)s WHERE id = %(id)s",
                {"comments": Json(comments), "id": row["id"]},
            )
            changed += 1
    return changed


ApiMode = Literal["all", "open", "closed"]
StatsRole = Literal["reviewer", "submitter"]
StatsSort = Literal["total", "merged", "declined", "rate", "username"]

# Number of days covered by each date range offered on the stats page.
# `None` means no lower bound.
STATS_RANGES: MappingProxyType[str, int | None] = MappingProxyType(
    {
        "all": None,
        "year": 365,
        "month": 30,
    }
)

# Column to sort by -> SQL expression. Only these are ever interpolated into a query.
STATS_SORT_COLUMNS: MappingProxyType[str, str] = MappingProxyType(
    {
        "total": "total",
        "merged": "merged",
        "declined": "declined",
        "rate": "merge_rate",
        "username": "username",
    }
)


class MergeStatsRow(TypedDict):
    username: str
    total: int
    merged: int
    declined: int
    author_requests: int
    work_requests: int
    merge_rate: float


class CommunityEditsQueue:
    """Schema
    id: Primary identifier
    submitter: username of person that made the request
    reviewer: The username of the person who reviewed the request
    url: URL of the merge request
    status: Either "Pending", "Merged", or "Declined"
    comment: Short note from reviewer (json blobs (can store timestamps, etc))
    created: created timestamp
    updated: update timestamp
    """

    TABLENAME = "community_edits_queue"

    TYPE: MappingProxyType[str, int] = MappingProxyType(
        {
            "WORK_MERGE": 1,
            "AUTHOR_MERGE": 2,
        }
    )

    STATUS: MappingProxyType[str, int] = MappingProxyType(
        {
            "DECLINED": 0,
            "PENDING": 1,
            "MERGED": 2,
        }
    )

    MODES: MappingProxyType[ApiMode, list[int]] = MappingProxyType(
        {
            "all": [STATUS["DECLINED"], STATUS["PENDING"], STATUS["MERGED"]],
            "open": [STATUS["PENDING"]],
            "closed": [STATUS["DECLINED"], STATUS["MERGED"]],
        }
    )

    @classmethod
    def get_requests(
        cls,
        limit: int = 50,
        page: int = 1,
        mode: ApiMode = "all",
        order_by_updated: Literal["asc", "desc"] | None = None,
        **kwargs,
    ):
        oldb = db.get_db()

        query_kwargs = {
            "limit": limit,
            "offset": limit * (page - 1),
            "vars": {**kwargs},
        }

        query_kwargs["where"] = cls.where_clause(mode, **kwargs)

        if order_by_updated:
            query_kwargs["order"] = f"updated {order_by_updated}"
        return oldb.select(cls.TABLENAME, **query_kwargs)

    @classmethod
    def get_counts_by_mode(cls, mode: ApiMode = "all", **kwargs):
        oldb = db.get_db()

        query = f"SELECT count(*) from {cls.TABLENAME}"

        if where_clause := cls.where_clause(mode, **kwargs):
            query = f"{query} WHERE {where_clause}"
        return oldb.query(query, vars=kwargs)[0]["count"]

    @classmethod
    def get_submitters(cls):
        oldb = db.get_db()
        query = f"SELECT DISTINCT submitter FROM {cls.TABLENAME}"
        return list(oldb.query(query))

    @classmethod
    def get_reviewers(cls):
        oldb = db.get_db()
        query = f"SELECT DISTINCT reviewer FROM {cls.TABLENAME} WHERE reviewer IS NOT NULL"
        return list(oldb.query(query))

    @classmethod
    def _stats_where(cls, role: StatsRole, since: dt.date | None) -> str:
        """WHERE clause for the stats queries: only closed requests are counted,
        so that merge percentages aren't skewed by requests still waiting."""
        closed = f"status IN ({cls.STATUS['DECLINED']}, {cls.STATUS['MERGED']})"
        where = f"{role} IS NOT NULL AND {closed}"
        if since:
            where += " AND updated >= %(since)s"
        return where

    @classmethod
    async def get_stats(
        cls,
        role: StatsRole,
        since: dt.date | None = None,
        sort: StatsSort = "total",
        order: Literal["asc", "desc"] = "desc",
        limit: int = 25,
        page: int = 1,
    ) -> list[MergeStatsRow]:
        """Per-librarian counts of closed merge requests.

        `role` picks whether requests are grouped by `reviewer` or `submitter`.
        `since` limits the counts to requests last updated on or after that date.
        Each row has: username, total, merged, declined, author_requests,
        work_requests and merge_rate (percentage of requests closed by merging).
        """
        if role not in ("reviewer", "submitter"):
            raise ValueError(f"Unknown stats role: {role}")
        if sort not in STATS_SORT_COLUMNS:
            raise ValueError(f"Unknown stats sort: {sort}")
        sort_column = STATS_SORT_COLUMNS[sort]
        direction = "ASC" if order == "asc" else "DESC"
        merged = cls.STATUS["MERGED"]
        declined = cls.STATUS["DECLINED"]

        query = f"""
            SELECT {role} AS username,
                count(*) AS total,
                count(*) FILTER (WHERE status = {merged}) AS merged,
                count(*) FILTER (WHERE status = {declined}) AS declined,
                count(*) FILTER (WHERE mr_type = {cls.TYPE["AUTHOR_MERGE"]}) AS author_requests,
                count(*) FILTER (WHERE mr_type = {cls.TYPE["WORK_MERGE"]}) AS work_requests,
                count(*) FILTER (WHERE status = {merged}) * 100.0 / count(*) AS merge_rate
            FROM {cls.TABLENAME}
            WHERE {cls._stats_where(role, since)}
            GROUP BY {role}
            ORDER BY {sort_column} {direction}, username ASC
            LIMIT %(limit)s OFFSET %(offset)s
        """
        rows = await fetch_all(
            query,
            {
                "since": since.isoformat() if since else None,
                "limit": limit,
                "offset": limit * (max(page, 1) - 1),
            },
        )
        return [
            {
                "username": row["username"],
                "total": int(row["total"]),
                "merged": int(row["merged"]),
                "declined": int(row["declined"]),
                "author_requests": int(row["author_requests"]),
                "work_requests": int(row["work_requests"]),
                "merge_rate": float(row["merge_rate"]),
            }
            for row in rows
        ]

    @classmethod
    async def get_stats_count(cls, role: StatsRole, since: dt.date | None = None) -> int:
        """Number of librarians `get_stats` would list across all pages."""
        if role not in ("reviewer", "submitter"):
            raise ValueError(f"Unknown stats role: {role}")
        query = f"SELECT count(DISTINCT {role}) AS count FROM {cls.TABLENAME} WHERE {cls._stats_where(role, since)}"
        return int(await fetch_val(query, {"since": since.isoformat() if since else None}))

    @classmethod
    def where_clause(cls, mode: ApiMode, **kwargs):
        wheres = []

        if kwargs.get("reviewer") is not None:
            wheres.append(
                # if reviewer="" then get all unassigned MRs
                "reviewer IS NULL" if not kwargs.get("reviewer") else "reviewer=$reviewer"
            )
        if "submitter" in kwargs:
            wheres.append(
                # If submitter not specified, default to any
                "submitter IS NOT NULL" if kwargs.get("submitter") is None else "submitter=$submitter"
            )
        # If status not specified, don't include it
        if "status" in kwargs and kwargs.get("status"):
            wheres.append("status=$status")
        if "url" in kwargs:
            wheres.append("url=$url")
        if "id" in kwargs:
            wheres.append("id=$id")

        status_list = [f"status={status}" for status in cls.MODES[mode]] if mode != "all" else []

        where_clause = ""

        if wheres:
            where_clause = f"{' AND '.join(wheres)}"
        if status_list:
            status_query = f"({' OR '.join(status_list)})"
            if where_clause:
                where_clause = f"{where_clause} AND {status_query}"
            else:
                where_clause = status_query

        return where_clause

    @classmethod
    async def submit_request(
        cls,
        url: str,
        submitter: str,
        reviewer: str | None = None,
        status: int = STATUS["PENDING"],
        comment: str | None = None,
        title: str | None = None,
        mr_type: int | None = None,
        unique_url: bool = False,
    ) -> int | None:
        """
        Inserts a new record into the table.

        With unique_url, nothing is inserted (and None returned) if a request with this URL already exists.

        Preconditions: All data validations should be completed before calling this method.
        """
        comments = [cls.create_comment(submitter, comment)] if comment else []
        async with connection() as conn:
            if unique_url:
                # url has no unique index, so serialize inserts per URL to close the exists/insert race.
                await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%(url)s))", {"url": url})
                if await (await conn.execute(f"SELECT 1 FROM {cls.TABLENAME} WHERE url = %(url)s LIMIT 1", {"url": url})).fetchone():
                    return None
            cursor = await conn.execute(
                f"INSERT INTO {cls.TABLENAME} (submitter, reviewer, url, status, comments, title, mr_type) "
                "VALUES (%(submitter)s, %(reviewer)s, %(url)s, %(status)s, %(comments)s, %(title)s, %(mr_type)s) "
                "RETURNING id",
                {
                    "submitter": submitter,
                    "reviewer": reviewer,
                    "url": url,
                    "status": status,
                    "comments": Json({"comments": comments}),
                    "title": title,
                    "mr_type": mr_type,
                },
            )
            row = await cursor.fetchone()
        return row["id"] if row else None

    @classmethod
    def submit_request_sync(
        cls,
        url: str,
        submitter: str,
        reviewer: str | None = None,
        status: int = STATUS["PENDING"],
        comment: str | None = None,
        title: str | None = None,
        mr_type: int | None = None,
    ) -> int | None:
        return async_bridge.run(cls.submit_request(url, submitter, reviewer, status, comment, title, mr_type))

    @classmethod
    async def exists(cls, url: str) -> bool:
        """Return whether a request with this URL already exists."""
        query = f"SELECT EXISTS (SELECT 1 FROM {cls.TABLENAME} WHERE url = %(url)s) AS request_exists"
        row = await fetch_one(query, {"url": url})
        return bool(row and row["request_exists"])

    @classmethod
    def exists_sync(cls, url: str) -> bool:
        return async_bridge.run(cls.exists(url))

    @classmethod
    async def update_request_status(cls, rid: int, status: int, reviewer: str, comment: str | None = None) -> int:
        """Update a request and append a comment atomically when supplied."""
        async with connection() as conn:
            update_kwargs: dict[str, Any] = {"rid": rid, "status": status, "reviewer": reviewer}
            comments_update = ""
            if comment:
                row = await (await conn.execute(f"SELECT comments FROM {cls.TABLENAME} WHERE id = %(rid)s FOR UPDATE", {"rid": rid})).fetchone()
                comments = (row["comments"] if row else None) or {"comments": []}
                comments["comments"].append(cls.create_comment(reviewer, comment))
                update_kwargs["comments"] = Json(comments)
                comments_update = ", comments = %(comments)s"
            cursor = await conn.execute(
                f"UPDATE {cls.TABLENAME} SET status = %(status)s, reviewer = %(reviewer)s, updated = DEFAULT{comments_update} WHERE id = %(rid)s",
                update_kwargs,
            )
            return cursor.rowcount

    @classmethod
    def update_request_status_sync(cls, rid: int, status: int, reviewer: str, comment: str | None = None) -> int:
        return async_bridge.run(cls.update_request_status(rid, status, reviewer, comment))

    @classmethod
    def assign_request(cls, rid: int, reviewer: str | None) -> dict[str, str | None]:
        """Changes assignees to the request with the given ID.

        This method only modifies requests that are not closed.

        If the given reviewer is the same as the request's reviewer, nothing is
        modified
        """
        request = cls.find_by_id(rid)

        if request["status"] not in cls.MODES["closed"]:
            if request["reviewer"] == reviewer:
                return {
                    "status": "error",
                    "error": f"{reviewer} is already assigned to this request",
                }
            oldb = db.get_db()

            oldb.update(
                cls.TABLENAME,
                where="id=$rid",
                reviewer=reviewer,
                status=cls.STATUS["PENDING"],
                updated=dt.datetime.now(dt.UTC).replace(tzinfo=None),
                vars={"rid": rid},
            )
            return {
                "reviewer": reviewer,
                "newStatus": get_status_for_view(cls.STATUS["PENDING"]),
            }
        return {"status": "error", "error": "This request has already been closed"}

    @classmethod
    def unassign_request(cls, rid: int):
        """
        Changes status of given request to "Pending", and sets reviewer to None.
        """
        oldb = db.get_db()
        oldb.update(
            cls.TABLENAME,
            where="id=$rid",
            status=cls.STATUS["PENDING"],
            reviewer=None,
            updated=dt.datetime.now(dt.UTC).replace(tzinfo=None),
            vars={"rid": rid},
        )

    @classmethod
    def comment_request(cls, rid: int, username: str, comment: str) -> int:
        oldb = db.get_db()

        comments = cls.get_comments(rid)
        comments["comments"].append(cls.create_comment(username, comment))

        return oldb.update(
            cls.TABLENAME,
            where="id=$rid",
            comments=json.dumps(comments),
            updated=dt.datetime.now(dt.UTC).replace(tzinfo=None),
            vars={"rid": rid},
        )

    @classmethod
    def find_by_id(cls, rid: int):
        """Returns the record with the given ID."""
        return cls.get_requests(id=rid)[0] or None

    @classmethod
    def get_comments(cls, rid: int):
        """Fetches the comments for the given request, or an empty comments object."""
        return cls.get_requests(id=rid)[0]["comments"] or {"comments": []}

    @classmethod
    def create_comment(cls, username: str, message: str) -> dict[str, str]:
        """Creates and returns a new comment with the given name and message.
        Timestamp set as current time.
        """
        return {
            # isoformat to avoid to-json issues
            "timestamp": dt.datetime.now(dt.UTC).replace(tzinfo=None).isoformat(),
            "username": username,
            "message": message,
            # XXX It may be easier to update these comments if they had IDs
        }


@public
def cached_get_counts_by_mode(mode: ApiMode = "all", reviewer="", **kwargs):
    return cache.background_memoize(
        CommunityEditsQueue.get_counts_by_mode,
        f"librarian_queue_counts_{mode}",
        timeout=dateutil.MINUTE_SECS,
    )(mode=mode, reviewer=reviewer, **kwargs)
