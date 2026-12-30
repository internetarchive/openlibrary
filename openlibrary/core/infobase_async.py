"""Async, read-only access to Infobase's tables, for hot read paths: ``get``, ``get_many`` and ``things`` stand in for
``site.get()``'s without blocking the event loop.

- Infobase (``site.get()``) stays the only writer, and handles every read this module doesn't. Nothing here writes a
  cache, so a read can't race a save that clears it.
- Documents are plain dicts, never Things, whose lazy attributes would read through the sync ``site``, cleaned up as
  the sync path cleans them (``legacy_docs.normalize``). Redirects and deleted documents come back as stored.
  ``get_revisions`` reads old revisions; everything else reads the latest.
- Keys a connection middleware makes up, such as ``/books/ia:...``, don't exist here.
- A query this module can't answer exactly raises ``UnsupportedQuery`` rather than approximate it.

A typed ``site.get().things()`` call runs synchronously on the event loop and
does a lot of work before its one indexed query: two in-process JSON round trips and
about two cache lookups per property of the type (#14078). ``things()`` here runs
the same query against the same tables, awaited, with the type schema and ids looked
up once per process.
"""

import functools
import json
import re
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from infogami import config
from openlibrary.core import infobase_cache, legacy_docs
from openlibrary.core.async_db import fetch_all, fetch_val
from openlibrary.core.schema import get_schema


class UnsupportedQuery(ValueError):
    """``things()`` only does exact matches on indexed properties of one type;
    use ``site.get().things()`` for anything else."""


# Infobase's datatype for a property's expected type (``readquery.find_datatype``).
_EXPECTED_TYPE_DATATYPES = {
    "/type/string": "str",
    "/type/int": "int",
    "/type/float": "float",
    "/type/boolean": "boolean",
    "/type/datetime": "datetime",
}
# A plain property name: no operators (``title~``), nesting (``works.key``) or labels (``a:title``).
_PLAIN_NAME = re.compile(r"[a-z_][a-z0-9_]*")
# Columns of the ``thing`` table rather than indexed properties.
_THING_COLUMNS = {"key", "created", "last_modified"}

# Types and properties almost never change, so these are looked up once per process.
_type_ids: dict[str, int] = {}
_type_datatypes: dict[str, dict[str, str]] = {}  # type key -> property name -> datatype
_property_ids: dict[tuple[int, str], int] = {}


@functools.cache
def _schema():
    return get_schema()


async def is_reading_log_public(user_key: str) -> bool:
    """Read only the public-reading-log flag from the Infobase preferences store."""
    return bool(
        await fetch_val(
            "SELECT json::jsonb ->> 'public_readlog' = 'yes' FROM store WHERE key = %(key)s",
            {"key": f"{user_key}/preferences"},
        )
    )


async def _type_id(type_key: str) -> int | None:
    if type_key not in _type_ids:
        if (type_id := await fetch_val("SELECT id FROM thing WHERE key = %(key)s", {"key": type_key})) is None:
            return None
        _type_ids[type_key] = type_id
    return _type_ids[type_key]


async def _datatypes(type_key: str) -> dict[str, str]:
    """Each property's datatype, from the type's latest revision."""
    if type_key not in _type_datatypes:
        data = await fetch_val(
            "SELECT d.data FROM thing t JOIN data d ON d.thing_id = t.id AND d.revision = t.latest_revision WHERE t.key = %(key)s",
            {"key": type_key},
        )
        datatypes = {}
        for prop in json.loads(data).get("properties", []) if data else []:
            expected = prop.get("expected_type")
            expected_key = expected.get("key") if isinstance(expected, dict) else expected
            datatypes[prop["name"]] = _EXPECTED_TYPE_DATATYPES.get(expected_key or "", "ref")
        _type_datatypes[type_key] = datatypes
    return _type_datatypes[type_key]


async def _property_id(type_id: int, name: str) -> int | None:
    if (type_id, name) not in _property_ids:
        if (property_id := await fetch_val("SELECT id FROM property WHERE type = %(type)s AND name = %(name)s", {"type": type_id, "name": name})) is None:
            return None
        _property_ids[type_id, name] = property_id
    return _property_ids[type_id, name]


def _value_datatype(value: Any, datatypes: dict[str, str], name: str) -> str:
    # Same order as readquery.find_datatype: the value's own type, then the schema,
    # then "str" for a property the type doesn't declare (e.g. OL's ``isbn_`` index).
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    return datatypes.get(name, "str")


async def get(key: str) -> dict[str, Any] | None:
    """The document at ``key``, like ``site.get().get(key)``, or None if there's none."""
    return (await get_many([key])).get(key)


async def get_many(keys: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Each document that exists, by key, like ``site.get().get_many(keys)``. On the loop serving requests a document
    comes from Infobase's Valkey document cache when it's there, else (and while Valkey is unreachable) from the
    database."""
    keys = list(dict.fromkeys(keys))
    found = await infobase_cache.get_multi_async(keys)
    if missing := [k for k in keys if k not in found]:
        rows = await fetch_all(
            "SELECT t.key, d.data FROM thing t JOIN data d ON d.thing_id = t.id AND d.revision = t.latest_revision WHERE t.key = ANY(%(keys)s)",
            {"keys": missing},
        )
        found |= {row["key"]: row["data"] for row in rows}
    return {key: legacy_docs.normalize(key, json.loads(doc)) for key, doc in found.items()}


async def get_last_modified(keys: Iterable[str]) -> dict[str, datetime]:
    """When each thing that exists was last saved, by key, without loading its document."""
    rows = await fetch_all("SELECT key, last_modified FROM thing WHERE key = ANY(%(keys)s)", {"keys": list(keys)})
    return {row["key"]: row["last_modified"] for row in rows}


async def get_referrers(keys: Iterable[str], type_key: str, name: str, limit: int) -> dict[str, list[str]]:
    """For each of ``keys``, the keys of up to ``limit`` things of one type whose property ``name`` refers to it. A nested
    property's name is dotted, like ``series.series``. Keys that nothing refers to are left out."""
    if not (keys := list(keys)) or (type_id := await _type_id(type_key)) is None or (key_id := await _property_id(type_id, name)) is None:
        return {}
    rows = await fetch_all(
        "SELECT target.key AS target, referrer.key FROM thing target CROSS JOIN LATERAL ("
        f"SELECT thing.key FROM {_schema().find_table(type_key, 'ref', name)} AS d JOIN thing ON thing.id = d.thing_id "
        "WHERE d.value = target.id AND d.key_id = %(key_id)s AND thing.type = %(type_id)s LIMIT %(limit)s"
        ") AS referrer WHERE target.key = ANY(%(keys)s)",
        {"keys": keys, "key_id": key_id, "type_id": type_id, "limit": limit},
    )
    referrers: dict[str, list[str]] = {}
    for row in rows:
        referrers.setdefault(row["target"], []).append(row["key"])
    return referrers


async def get_revisions(pairs: Iterable[tuple[str, int]]) -> dict[tuple[str, int], dict[str, Any]]:
    """The document at each ``(key, revision)`` that exists, in one query."""
    # Postgres rejects the whole query if a number doesn't fit its int column.
    if not (wanted := [(key, revision) for key, revision in pairs if 0 < revision < 2**31]):
        return {}
    rows = await fetch_all(
        "SELECT t.key, d.revision, d.data FROM unnest(%(keys)s::text[], %(revisions)s::int[]) AS wanted(key, revision) "
        "JOIN thing t ON t.key = wanted.key JOIN data d ON d.thing_id = t.id AND d.revision = wanted.revision",
        {"keys": [key for key, _ in wanted], "revisions": [revision for _, revision in wanted]},
    )
    return {(row["key"], row["revision"]): legacy_docs.normalize(row["key"], json.loads(row["data"])) for row in rows}


async def get_versions(key: str, author: str | None = None, offset: int = 0, limit: int = 20) -> list[dict[str, Any]]:
    """The versions of the document at ``key``, newest first, like ``/versions`` on Infobase's server but without
    ``ip``: one row per save with its transaction's columns. ``author`` is an author's key, ``limit`` is capped at
    1000, and a key that doesn't exist gives no versions."""
    params: dict[str, Any] = {"key": key, "author": author, "offset": max(offset, 0), "limit": max(min(limit, 1000), 0)}
    # Production's transaction and version tables differ from Infobase's schema, so these follow the infobase config.
    flags = config.get("infobase") or {}
    columns = ["thing.key", "version.revision", "transaction.id", "transaction.action", "transaction.author_id", "transaction.comment"]
    columns += ["transaction.created", "transaction.changes", "transaction.data"]
    if flags.get("use_bot_column") is not False:
        columns.append("transaction.bot")
    if flags.get("use_machine_comment"):
        columns.append("version.machine_comment")
    columns.append("author.key AS author")
    return await fetch_all(
        f"SELECT {', '.join(columns)} "
        "FROM version JOIN thing ON thing.id = version.thing_id JOIN transaction ON transaction.id = version.transaction_id "
        "LEFT JOIN thing author ON author.id = transaction.author_id "
        "WHERE thing.key = %(key)s AND (%(author)s::text IS NULL OR author.key = %(author)s) "
        "ORDER BY transaction.created DESC OFFSET %(offset)s LIMIT %(limit)s",
        params,
    )


async def things(query: dict[str, Any]) -> list[str]:
    """Keys of the things matching ``query``, like ``site.get().things(query)``.

    Supports ``{"type": T, name: value, ..., "limit": n}``: exact matches on indexed
    properties of one type. A list of strings for a string property matches things with
    any of them. Raises ``UnsupportedQuery`` for anything else.
    """
    conditions = dict(query)
    type_key = conditions.pop("type", None)
    try:
        limit = min(int(conditions.pop("limit", 20)), 1000)
    except TypeError, ValueError:
        raise UnsupportedQuery(query) from None  # Infobase falls back to its default limit
    if not isinstance(type_key, str) or not conditions:
        raise UnsupportedQuery(query)

    if (type_id := await _type_id(type_key)) is None:
        return []
    datatypes = await _datatypes(type_key)

    tables = ["thing"]
    wheres = ["thing.type = %(type_id)s"]
    params: dict[str, Any] = {"type_id": type_id, "limit": limit}
    for i, (name, value) in enumerate(conditions.items()):
        if name in _THING_COLUMNS or not _PLAIN_NAME.fullmatch(name) or value is None or isinstance(value, dict):
            raise UnsupportedQuery(query)
        datatype = _value_datatype(value, datatypes, name)
        any_of = isinstance(value, list)
        if any_of and not (datatype == "str" and all(isinstance(v, str) for v in value)):
            raise UnsupportedQuery(query)
        # Table names come from Open Library's schema, never from the query.
        if (table := _schema().find_table(type_key, datatype, name)) is None:
            raise UnsupportedQuery(query)
        if (key_id := await _property_id(type_id, name)) is None:
            return []  # no thing has ever had this property
        if datatype == "ref" and (value := await fetch_val("SELECT id FROM thing WHERE key = %(key)s", {"key": value})) is None:
            return []
        tables.append(f"{table} AS d{i}")
        wheres += [f"d{i}.thing_id = thing.id", f"d{i}.key_id = %(key_id{i})s", f"d{i}.value = ANY(%(value{i})s)" if any_of else f"d{i}.value = %(value{i})s"]
        params |= {f"key_id{i}": key_id, f"value{i}": value}

    rows = await fetch_all(f"SELECT thing.key FROM {', '.join(tables)} WHERE {' AND '.join(wheres)} LIMIT %(limit)s", params)
    return [row["key"] for row in rows]


async def latest_data_of_type(type_key: str, limit: int = 1000) -> list[dict[str, Any]]:
    """The latest revision's data of up to ``limit`` things of one type, like ``site.get_many(site.things({"type": T}))``.

    For small, rarely edited types such as ``/type/language``.
    """
    if (type_id := await _type_id(type_key)) is None:
        return []
    rows = await fetch_all(
        "SELECT t.key, d.data FROM thing t JOIN data d ON d.thing_id = t.id AND d.revision = t.latest_revision WHERE t.type = %(type_id)s LIMIT %(limit)s",
        {"type_id": type_id, "limit": limit},
    )
    return [legacy_docs.normalize(row["key"], json.loads(row["data"])) for row in rows]
