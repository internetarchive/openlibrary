#!/usr/bin/env python
"""Open Library plugin for infobase."""

import datetime as dt
import functools
import json
import logging
import logging.config
import os
import re
import sys

import web

from infogami.infobase import cache as _ib_cache
from infogami.infobase import config, dbstore, server
from openlibrary.core import infobase_cache
from openlibrary.plugins.upstream.utils import strip_accents

from ..utils.isbn import isbn_10_to_isbn_13, isbn_13_to_isbn_10, normalize_isbn

# relative import
from .openlibrary import schema

logger = logging.getLogger("infobase.ol")


def init_plugin():
    """Initialize infobase plugin."""
    from infogami.infobase import common, dbstore, server

    dbstore.default_schema = schema.get_schema()

    # Replace infobase Indexer with OL custom Indexer
    dbstore.Indexer = OLIndexer

    if config.get("errorlog"):
        common.record_exception = lambda: save_error(config.errorlog, "infobase")  # type: ignore[attr-defined]

    # Creates server._infobase, which olbase.events adds its listener to.
    server.get_site("openlibrary.org")
    setup_logging()

    # Count and stats queries that the models and /admin/stats make in-process
    server.app.add_mapping(r"/([^/]*)/count_editions_by_author", __name__ + ".count_editions_by_author")
    server.app.add_mapping(r"/([^/]*)/count_editions_by_work", __name__ + ".count_editions_by_work")
    server.app.add_mapping(r"/([^/]*)/count_edits_by_user", __name__ + ".count_edits_by_user")
    server.app.add_mapping(r"/([^/]*)/stats/(\d\d\d\d-\d\d-\d\d)", __name__ + ".stats")


def setup_logging():
    try:
        logconfig = config.get("logging_config_file")
        if logconfig and os.path.exists(logconfig):
            logging.config.fileConfig(logconfig, disable_existing_loggers=False)
        logger.info("logging initialized")
        logger.debug("debug")
    except Exception as e:
        print("Unable to set logging configuration:", str(e), file=sys.stderr)
        raise


def get_db():
    site = server.get_site("openlibrary.org")
    return site.store.db


@functools.cache
def get_property_id(type, name):
    db = get_db()
    type_id = get_thing_id(type)
    try:
        return db.where("property", type=type_id, name=name)[0].id
    except IndexError:
        return None


def get_thing_id(key):
    try:
        return get_db().where("thing", key=key)[0].id
    except IndexError:
        return None


# `count(table, ...)` interpolates `table` raw into the SQL. All current
# callers pass a hard-coded literal ("edition_ref"), but limit the accepted
# values explicitly so a future caller can't turn this into a SQL injection
# sink by forwarding user input as the table name. Add to the set if a new
# legitimate caller needs to count a different table.
_COUNT_ALLOWED_TABLES = frozenset({"edition_ref"})


def count(table, type, key, value):
    if table not in _COUNT_ALLOWED_TABLES:
        raise ValueError(f"Invalid table: {table!r}. Must be one of {sorted(_COUNT_ALLOWED_TABLES)}.")
    pid = get_property_id(type, key)

    value_id = get_thing_id(value)
    if value_id is None:
        return 0
    return (
        get_db()
        .query(
            "SELECT count(*) FROM " + table + " WHERE key_id=$pid AND value=$value_id",
            vars=locals(),
        )[0]
        .count
    )


class count_editions_by_author:
    @server.jsonify
    def GET(self, sitename):
        i = server.input("key")
        return count("edition_ref", "/type/edition", "authors", i.key)


class count_editions_by_work:
    @server.jsonify
    def GET(self, sitename):
        i = server.input("key")
        return count("edition_ref", "/type/edition", "works", i.key)


class count_edits_by_user:
    @server.jsonify
    def GET(self, sitename):
        i = server.input("key")
        author_id = get_thing_id(i.key)
        return (
            get_db()
            .query(
                "SELECT count(*) as count FROM transaction WHERE author_id=$author_id",
                vars=locals(),
            )[0]
            .count
        )


class stats:
    @server.jsonify
    def GET(self, sitename, today):
        return dict(self.stats(today))

    def stats(self, today):
        tomorrow = self.nextday(today)
        yield "edits", self.edits(today, tomorrow)
        yield "edits_by_bots", self.edits(today, tomorrow, bots=True)
        yield "new_accounts", self.new_accounts(today, tomorrow)

    def nextday(self, today):
        return get_db().query("SELECT date($today) + 1 AS value", vars=locals())[0].value

    def edits(self, today, tomorrow, bots=False):
        tables = "version v, transaction t"
        where = "v.transaction_id=t.id AND t.created >= date($today) AND t.created < date($tomorrow)"

        if bots:
            where += " AND t.author_id IN (SELECT thing_id FROM account WHERE bot = 't')"

        return self.count(tables=tables, where=where, vars=locals())

    def new_accounts(self, today, tomorrow):
        type_user = get_thing_id("/type/user")
        return self.count(
            "thing",
            "type=$type_user AND created >= date($today) AND created < date($tomorrow)",
            vars=locals(),
        )

    def count(self, tables, where, vars):
        return get_db().select(what="count(*) as value", tables=tables, where=where, vars=vars)[0].value


def write(path, data):
    dir = os.path.dirname(path)
    if not os.path.exists(dir):
        os.makedirs(dir)
    with open(path, "w") as file:
        file.write(data)


def save_error(dir, prefix):
    try:
        logger.error("Error", exc_info=True)
        error = web.djangoerror()
        now = dt.datetime.now(dt.UTC).replace(tzinfo=None)
        path = "%s/%04d-%02d-%02d/%s-%02d%02d%02d.%06d.html" % (
            dir,
            now.year,
            now.month,
            now.day,
            prefix,
            now.hour,
            now.minute,
            now.second,
            now.microsecond,
        )
        logger.error("Error saved to %s", path)
        write(path, web.safestr(error))
    except Exception:
        logger.error("Exception in saving the error", exc_info=True)


# openlibrary.utils can't be imported directly because
# openlibrary.plugins.openlibrary masks openlibrary module
olmemcache = __import__("openlibrary.utils.olmemcache", None, None, ["x"])


def MemcachedDict(servers=None):
    servers = servers or []
    """Cache implementation with OL customized memcache client."""
    client = infobase_cache.Client(olmemcache.Client(servers))
    return _ib_cache.MemcachedDict(memcache_client=client)


_ib_cache.register_cache("memcache", MemcachedDict)


def _process_key(key):
    mapping = (
        "/l/",
        "/languages/",
        "/a/",
        "/authors/",
        "/b/",
        "/books/",
        "/user/",
        "/people/",
    )
    for old, new in web.group(mapping, 2):
        if key.startswith(old):
            return new + key[len(old) :]
    return key


def _process_data(data):
    if isinstance(data, list):
        return [_process_data(d) for d in data]
    elif isinstance(data, dict):
        if "key" in data:
            data["key"] = _process_key(data["key"])
        return {k: _process_data(v) for k, v in data.items()}
    else:
        return data


def safeint(value, default=0):
    """Convert the value to integer. Returns default, if the conversion fails."""
    try:
        return int(value)
    except Exception:
        return default


def fix_table_of_contents(table_of_contents):
    """Some books have bad table_of_contents. This function converts them in to correct format."""

    core_fields = ("level", "label", "title", "pagenum")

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
            level = safeint(r.get("level", "0"), 0)
            label = r.get("label", "")
            title = r.get("title", "")
            pagenum = r.get("pagenum", "")
            # Only the core fields need coercing; anything else a toc_item
            # carries (authors, subtitle, description, ...) passes through.
            extra_fields = {k: v for k, v in r.items() if k not in core_fields}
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
    return [row for row in d if any(row.get(k) for k in core_fields)]


def process_json(key, json_str):
    if key is None or json_str is None:
        return None
    base = key[1:].split("/")[0]
    if base in [
        "authors",
        "books",
        "works",
        "languages",
        "people",
        "usergroup",
        "permission",
    ]:
        data = json.loads(json_str)
        data = _process_data(data)

        if base == "books" and "table_of_contents" in data:
            data["table_of_contents"] = fix_table_of_contents(data["table_of_contents"])

        json_str = json.dumps(data)
    return json_str


dbstore.process_json = process_json

_Indexer = dbstore.Indexer

re_normalize = re.compile("[^[:alphanum:] ]", re.UNICODE)


class OLIndexer(_Indexer):  # type: ignore[misc,valid-type]
    """OL custom indexer to index normalized_title etc."""

    def compute_index(self, doc):
        type = self.get_type(doc)

        if type == "/type/edition":
            doc = self.process_edition_doc(doc)

        return _Indexer.compute_index(self, doc)

    def get_type(self, doc):
        return doc.get("type", {}).get("key")

    def process_edition_doc(self, doc):
        """Process edition doc to add computed fields used for import.

        Make the computed field names end with an underscore to avoid conflicting with regular fields.
        """
        doc = dict(doc)

        title = doc.get("title", "")
        doc["normalized_title_"] = self.normalize_edition_title(title)

        isbns = doc.get("isbn_10", []) + doc.get("isbn_13", [])
        isbns = [normalize_isbn(isbn) for isbn in isbns if normalize_isbn(isbn)]
        doc["isbn_"] = self.expand_isbns(isbns)
        return doc

    def normalize_edition_title(self, title):
        if isinstance(title, bytes):
            title = title.decode("utf-8", "ignore")

        if not isinstance(title, str):
            return ""

        norm = strip_accents(title).lower()
        norm = norm.replace(" and ", " ")
        if norm.startswith("the "):
            norm = norm[4:]
        elif norm.startswith("a "):
            norm = norm[2:]
        return norm.replace(" ", "")[:25]

    def expand_isbns(self, isbns):
        """Expands the list of isbns by adding ISBN-10 for ISBN-13 and vice-verse."""
        s = set(isbns)
        for isbn in isbns:
            if len(isbn) == 10:
                s.add(isbn_10_to_isbn_13(isbn))
            else:
                s.add(isbn_13_to_isbn_10(isbn))
        return [isbn for isbn in s if isbn is not None]
