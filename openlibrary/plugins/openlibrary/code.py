"""
Open Library Plugin.
"""

import datetime as dt
import gzip
import json
import logging
import math
import os
import random
import sys
from time import time
from urllib.parse import parse_qs, parse_qsl, quote, urlencode

import web
import yaml

import infogami
from openlibrary.core import db  # noqa: TID251
from openlibrary.core.batch_imports import (
    batch_import,
)
from openlibrary.core.env import get_deployment_name, get_ol_env
from openlibrary.core.imports import BATCH_SORT_COLUMNS, IMPORT_ITEM_STATUSES, Batch
from openlibrary.core.jinja import render_jinja_macro, render_jinja_template
from openlibrary.core.shell import SiteLayoutTemplate
from openlibrary.i18n import gettext as _
from openlibrary.i18n import ungettext
from openlibrary.plugins.upstream.utils import get_coverstore_public_url, setup_requests
from openlibrary.utils.request_context import (
    req_context,
    set_context_from_legacy_web_py,
    site,
)

# make sure infogami.config.features is set
if not hasattr(infogami.config, "features"):
    infogami.config.features = []  # type: ignore[attr-defined]


import openlibrary.core.stats
from infogami.core.db import ValidationException
from infogami.infobase import client
from infogami.utils import delegate, features, i18n, macro, template
from infogami.utils.app import metapage
from infogami.utils.view import (
    add_flash_message,
    public,
    render,
    render_template,
    safeint,
)
from openlibrary.accounts import get_current_user
from openlibrary.core.lending import get_availability
from openlibrary.core.models import Edition
from openlibrary.plugins.openlibrary import processors
from openlibrary.plugins.openlibrary.stats import increment_error_count
from openlibrary.utils import csp
from openlibrary.utils.isbn import canonical, isbn_13_to_isbn_10
from openlibrary.utils.sentry import get_sentry


def setup_contextvars(handler):
    """Processor that sets up context variables for the entire request lifecycle.

    This ensures RequestContextVars are available during template rendering
    and throughout the entire request.

    IMPORTANT: We DON'T wrap in a new context here because that would isolate
    the context variables to just this processor. Instead, we set them in the
    current context so they're available to all subsequent processors and templates.
    """
    # Set context variables for this request
    set_context_from_legacy_web_py()

    # Run the handler (and all subsequent processors)
    return handler()


# Infogami has already initialized web.ctx.site and language. Set ContextVars
# before any OL processor can read them; leave them available for layout rendering.
delegate.app.add_processor(setup_contextvars)
# Before any processor that can answer without calling the rest, such as CORS preflight.
delegate.app.add_processor(web.loadhook(lambda: web.header(csp.HEADER, csp.POLICY)))
delegate.app.add_processor(processors.ReadableUrlProcessor())
delegate.app.add_processor(processors.ProfileProcessor())
delegate.app.add_processor(
    processors.CORSProcessor(
        cors_paths={"/opds"},
        cors_prefixes={"/api/", "/opds/"},
    )
)
delegate.app.add_processor(processors.PreferenceProcessor())
delegate.app.add_processor(processors.ExperimentsProcessor())
# Refer to https://github.com/internetarchive/openlibrary/pull/10005 to force patron's to login
# delegate.app.add_processor(processors.RequireLogoutProcessor())

try:
    from infogami.plugins.api import code as api
except:
    api = None  # type: ignore[assignment]

# http header extension for OL API
infogami.config.http_ext_header_uri = "http://openlibrary.org/dev/docs/api"  # type: ignore[attr-defined]

# setup special connection with caching support
from openlibrary.plugins.openlibrary import connection

client._connection_types["ol"] = connection.OLConnection  # type: ignore[assignment]
infogami.config.infobase_parameters = {"type": "ol"}

# set up infobase schema. required when running in standalone mode.
from openlibrary.core import schema

schema.register_schema()

from openlibrary.core import models

models.register_models()
models.register_types()

import openlibrary.core.lists.model as list_models

list_models.register_models()
list_models.register_types()

# Remove movefiles install hook. openlibrary manages its own files.
infogami._install_hooks = [h for h in infogami._install_hooks if h.__name__ != "movefiles"]

from openlibrary.plugins.openlibrary import bulk_tag, lists

lists.setup()
bulk_tag.setup()

logger = logging.getLogger("openlibrary")


class hooks(client.hook):
    def before_new_version(self, page):
        s = site.get()

        user = get_current_user()
        account = user and user.get_account()
        if account and account.is_blocked():
            raise ValidationException("Your account has been suspended. You are not allowed to make any edits.")

        if page.key.startswith("/a/") or page.key.startswith("/authors/"):
            if page.type.key == "/type/author":
                return

            books = s.things({"type": "/type/edition", "authors": page.key})
            books = books or s.things({"type": "/type/work", "authors": {"author": {"key": page.key}}})
            if page.type.key == "/type/delete" and books:
                raise ValidationException(
                    "This Author page cannot be deleted as %d record(s) still reference this id. Please remove or reassign before trying again. Referenced by: %s"
                    % (len(books), books)
                )
            elif page.type.key != "/type/author" and books:
                raise ValidationException("Changing type of author pages is not allowed.")


@infogami.action
def sampledump():
    """Creates a dump of objects from OL database for creating a sample database."""

    def expand_keys(keys):
        def f(k):
            if isinstance(k, dict):
                return site.get().things(k)
            elif k.endswith("*"):
                return site.get().things({"key~": k})
            else:
                return [k]

        result = []
        for k in keys:
            d = f(k)
            result += d
        return result

    def get_references(data, result=None):
        if result is None:
            result = []

        if isinstance(data, dict):
            if "key" in data:
                result.append(data["key"])
            else:
                get_references(data.values(), result)
        elif isinstance(data, list):
            for v in data:
                get_references(v, result)
        return result

    visiting = {}
    visited = set()

    def visit(key):
        if key in visited or key.startswith("/type/"):
            return
        elif key in visiting:
            # This is a case of circular-dependency. Add a stub object to break it.
            print(json.dumps({"key": key, "type": visiting[key]["type"]}))
            visited.add(key)
            return

        thing = site.get().get(key)
        if not thing:
            return

        d = thing.dict()
        d.pop("permission", None)
        d.pop("child_permission", None)
        d.pop("table_of_contents", None)

        visiting[key] = d
        for ref in get_references(d.values()):
            visit(ref)
        visited.add(key)

        print(json.dumps(d))

    keys = [
        "/scan_record",
        "/scanning_center",
        {"type": "/type/scan_record", "limit": 10},
    ]
    keys = expand_keys(keys) + ["/b/OL%dM" % i for i in range(1, 100)]
    visited = set()

    for k in keys:
        visit(k)


@infogami.action
def sampleload(filename="sampledump.txt.gz"):

    with gzip.open(filename) if filename.endswith(".gz") else open(filename) as file:
        queries = [json.loads(line) for line in file]

    print(site.get().save_many(queries, action="infogami-sampleload-action"))


class routes(delegate.page):
    path = "/developers/routes"

    def GET(self):
        class ModulesToStr(json.JSONEncoder):
            def default(self, obj):
                if isinstance(obj, metapage):
                    return obj.__module__ + "." + obj.__name__
                return super().default(obj)

        from openlibrary import code

        return "<pre>%s</pre>" % json.dumps(
            code.delegate.pages,
            cls=ModulesToStr,
            indent=4,
            separators=(",", ": "),
        )


class team(delegate.page):
    path = "/about/team"

    def GET(self):
        # Local imports: this handler is temporary and goes with the Templetor template.
        from markupsafe import escape

        from infogami.utils.context import context

        context.setdefault("cssfile", "team")
        body = render_jinja_template("about/index.html.jinja")
        # web.py's layout reads the title off the result, already escaped, as from Templetor's $var.
        return web.template.TemplateResult(__body__=body, title=escape(_("The Open Library Team")))


class snippets(delegate.page):
    path = "/snippets"

    def GET(self):
        # Local imports: this handler is temporary; FastAPI serves the same page.
        from markupsafe import escape

        from infogami.utils.context import context

        context.setdefault("cssfile", "snippets")
        user = get_current_user()
        body = render_jinja_template(
            "snippets.html.jinja",
            can_delete=bool(user and user.is_super_librarian_or_higher()),
            covers_host=get_coverstore_public_url(),
        )
        # web.py's layout reads the title off the result, already escaped, as from Templetor's $var.
        return web.template.TemplateResult(__body__=body, title=escape(_("Snippets")))


class addbook(delegate.page):
    path = "/addbook"

    def GET(self):
        d = {"type": site.get().get("/type/edition")}

        i = web.input()
        author = i.get("author") and site.get().get(i.author)
        if author:
            d["authors"] = [author]

        page = site.get().new("", d)
        return render.edit(page, self.path, "Add Book")

    def POST(self):
        from infogami.core.code import edit

        key = site.get().new_key("/type/edition")
        web.ctx.path = key
        return edit().POST(key)


class widget(delegate.page):
    path = r"(/works/OL\d+W|/books/OL\d+M)/widget"

    def GET(self, key: str):  # type: ignore[override]
        olid = key.rsplit("/", maxsplit=1)[-1]
        item = site.get().get(key)
        is_work = key.startswith("/works/")
        item["olid"] = olid
        item["availability"] = get_availability(
            "openlibrary_work" if is_work else "openlibrary_edition",
            [olid],
        ).get(olid)
        item["authors"] = [web.storage(key=a.key, name=a.name or None) for a in item.get_authors()]
        return delegate.RawText(
            render_template("widget", format_work_data(item) if is_work else item),
            content_type="text/html",
        )


def format_work_data(work):
    d = dict(work)

    key = work.get("key", "")
    # New solr stores the key as /works/OLxxxW
    if not key.startswith("/works/"):
        key = "/works/" + key

    d["url"] = key
    d["title"] = work.get("title", "")

    if "author_key" in work and "author_name" in work:
        d["authors"] = [{"key": key, "name": name} for key, name in zip(work["author_key"], work["author_name"])]

    if "cover_edition_key" in work:
        coverstore_url = get_coverstore_public_url()
        d["cover_url"] = f"{coverstore_url}/b/olid/{work['cover_edition_key']}-M.jpg"

    d["read_url"] = "//archive.org/stream/" + work["ia"][0]
    return d


class addauthor(delegate.page):
    path = "/addauthor"

    def POST(self):
        if not (get_current_user()):
            raise web.unauthorized()
        i = web.input("name")
        if len(i.name) < 2:
            return web.badrequest()
        key = site.get().new_key("/type/author")
        web.ctx.path = key
        site.get().save(
            {"key": key, "name": i.name, "type": {"key": "/type/author"}},
            comment="New Author",
            action="create-author",
        )
        raise web.HTTPError("200 OK", {}, key)


class clonebook(delegate.page):
    def GET(self):
        from infogami.core.code import edit  # noqa: F401 side effects may be needed

        i = web.input("key")
        page = site.get().get(i.key)
        if page is None:
            raise web.seeother(i.key)
        else:
            d = page._getdata()
            for k in ["isbn_10", "isbn_13", "lccn", "oclc"]:
                d.pop(k, None)
            return render.edit(page, "/addbook", "Clone Book")


class robotstxt(delegate.page):
    path = "/robots.txt"

    def GET(self):
        web.header("Content-Type", "text/plain")
        is_dev = get_ol_env().LOCAL_DEV or web.ctx.host != "openlibrary.org"
        robots_file = "norobots.txt" if is_dev else "robots.txt"
        return web.ok(open(f"static/{robots_file}").read())


class serviceworker(delegate.page):
    path = "/sw.js"

    def GET(self):
        web.header("Content-Type", "text/javascript")
        return web.ok(open("static/build/js/sw.js").read())


class assetlinks(delegate.page):
    path = "/.well-known/assetlinks"

    def GET(self):
        web.header("Content-Type", "application/json")
        return web.ok(open("static/.well-known/assetlinks.json").read())


class opensearchxml(delegate.page):
    path = "/opensearch.xml"

    def GET(self):
        web.header("Content-Type", "text/plain")
        return web.ok(open("static/opensearch.xml").read())


class health(delegate.page):
    path = "/health"

    def GET(self):
        web.header("Content-Type", "text/plain")
        return web.ok("OK")


class health_webpy(delegate.page):
    """Health check that always reaches web.py. On Kubernetes the gateway sends /health to FastAPI,
    so HAProxy checks web.py with this path instead (olsystem: etc/haproxy/haproxy.cfg, backend ol-web-k8s).
    FastAPI must never register it.

    Keep it until web.py is retired: removing or porting it would fail that check and move all
    Kubernetes traffic to the VMs."""

    path = "/health/webpy"

    def GET(self):
        web.header("Content-Type", "text/plain")
        return web.ok("OK")


def remove_high_priority(query: str) -> str:
    """
    Remove `high_priority=true` and `high_priority=false` from query parameters,
    as the API expects to pass URL parameters through to another query, and
    these may interfere with that query.

    >>> remove_high_priority('high_priority=true&v=1')
    'v=1'
    """
    query_params = parse_qs(query)
    query_params.pop("high_priority", None)
    new_query = urlencode(query_params, doseq=True)
    return new_query


class batch_imports(delegate.page):
    """
    The batch import endpoint. Expects a JSONL file POSTed with multipart/form-data.
    """

    path = "/imports/batches/new"

    def GET(self):
        return render_template("batch_import.html", batch_result=None)

    def POST(self):
        user_key = delegate.context.user and delegate.context.user.key

        if not user_key:
            raise Forbidden("Must be logged in to create a batch import.")

        import_status = "pending" if user_key in _get_members_of_group("/usergroup/admin") else "needs_review"

        # Get the upload from web.py. See the template for the <form> used.
        batch_result = None
        form_data = web.input()
        if form_data.get("batchImportFile"):
            batch_result = batch_import(form_data["batchImportFile"], import_status=import_status)
        elif form_data.get("batchImportText"):
            batch_result = batch_import(
                form_data["batchImportText"].encode("utf-8"),
                import_status=import_status,
            )
        else:
            add_flash_message(
                "error",
                "Either attach a JSONL file or copy/paste JSONL into the text area.",
            )

        return render_template("batch_import.html", batch_result=batch_result)


def _require_admin():
    """Raise 403 unless the current user is logged in and an admin."""
    user_key = delegate.context.user and delegate.context.user.key
    if not user_key or user_key not in _get_members_of_group("/usergroup/admin"):
        raise Forbidden("Permission Denied.")


class BatchImportView(delegate.page):
    path = r"/imports/batches/(\d+)"

    def GET(self, batch_id):
        # A batch view exposes its import rows and the submitter's identity, so
        # it is limited to the batch's submitter and to admins. The 403 is
        # identical whether or not the batch exists, so a non-admin cannot use
        # this endpoint to probe which batch ids exist.
        user = delegate.context.user
        user_key = user and user.key
        if not user_key:
            raise Forbidden("Permission Denied.")
        is_admin = user_key in _get_members_of_group("/usergroup/admin")

        batch_rows = db.select("import_batch", where="id=$batch_id", vars=locals())
        batch = batch_rows[0] if batch_rows else None
        if not is_admin and (batch is None or batch.submitter != user.get_username()):
            raise Forbidden("Permission Denied.")
        if batch is None:
            raise web.notfound()

        i = web.input(page=1, limit=10, sort="added_time asc", status="", error="")
        page = int(i.page)
        limit = int(i.limit)
        sort = i.sort
        status = i.status if i.status in IMPORT_ITEM_STATUSES else None
        error = i.error or None
        items_where = "batch_id=$batch_id"
        if status:
            items_where += " AND status=$status"
        if error:
            items_where += " AND error=$error"

        valid_sort_fields = ["added_time", "import_time", "status"]
        sort_field, sort_order = sort.split()
        if sort_field not in valid_sort_fields or sort_order not in ["asc", "desc"]:
            sort_field = "added_time"
            sort_order = "asc"

        offset = (page - 1) * limit
        total_rows = db.query(
            f"SELECT COUNT(*) AS count FROM import_item WHERE {items_where}",
            vars=locals(),
        )[0].count

        rows = db.select(
            "import_item",
            where=items_where,
            order=f"{sort_field} {sort_order}",
            limit=limit,
            offset=offset,
            vars=locals(),
        )

        status_counts = list(
            db.query(
                "SELECT status, COUNT(*) AS count FROM import_item WHERE batch_id=$batch_id GROUP BY status",
                vars=locals(),
            )
        )
        error_counts = list(
            db.query(
                "SELECT error, COUNT(*) AS count FROM import_item WHERE batch_id=$batch_id AND status='failed' GROUP BY error ORDER BY count DESC, error",
                vars=locals(),
            )
        )

        summary = web.storage(
            batch_id=batch.id,
            name=batch.name,
            submitter=batch.submitter,
            added_time=batch.submit_time,
            comments=None,
            status_counts={sc.status: sc.count for sc in status_counts},
        )

        return render_template(
            "batch_import_view.html",
            batch=batch,
            rows=rows,
            total_rows=total_rows,
            page=page,
            limit=limit,
            sort=sort,
            status_counts=status_counts,
            error_counts=error_counts,
            status=status,
            error=error,
            summary=summary,
            statuses=IMPORT_ITEM_STATUSES,
        )


class BatchImportApprove(delegate.page):
    """
    Approve `batch_id`, with a `status` of `needs_review`, for import.

    Approval changes state, so it is a POST, not a GET: a state-changing GET can
    be fired by a crawler, a prefetch, or a link an admin is tricked into
    following (CSRF). The GET is inert and redirects to the batch view, where
    Approve is rendered as a POST form.

    CSRF protection rests on the auth cookie (``LOGIN_COOKIE_NAME`` ->
    ``session``) being ``SameSite=Lax``, so a forged cross-site POST arrives
    without the admin's session and fails the admin check below.
    ``test_session_cookie_is_samesite_lax`` is the tripwire that fails loudly if
    that cookie attribute is ever weakened. (``s3`` carries archive.org API keys,
    not the Open Library session, so it is not what protects this endpoint.)
    """

    path = r"/imports/batches/approve/(\d+)"

    def GET(self, batch_id):
        # Inert: never changes state. Send the admin to the batch view, where
        # the Approve action is a POST form.
        return web.seeother(f"/imports/batches/{batch_id}")

    def POST(self, batch_id):
        user_key = delegate.context.user and delegate.context.user.key
        if user_key not in _get_members_of_group("/usergroup/admin"):
            raise Forbidden("Permission Denied.")

        db.query(
            """
            UPDATE import_item
            SET status = 'pending'
            WHERE batch_id = $batch_id AND status = 'needs_review';
            """,
            vars=locals(),
        )

        return web.seeother(f"/imports/batches/{batch_id}")


class BatchImportList(delegate.page):
    """
    Lists batch imports, optionally only those with items of a given `status`
    and those whose name matches `name` (see `Batch.list_summaries`).
    """

    path = r"/imports/batches"

    DEFAULT_SORT = "added_time desc"
    MAX_LIMIT = 100

    def GET(self):
        # Lists batches across all submitters, with their names -- admins only.
        _require_admin()

        i = web.input(page=1, limit=10, sort=self.DEFAULT_SORT, status="", name="")
        page = max(1, safeint(i.page, 1))
        limit = min(max(1, safeint(i.limit, 10)), self.MAX_LIMIT)
        status = i.status if i.status in IMPORT_ITEM_STATUSES else None
        name = i.name.strip() or None

        sort_field, sort_order = i.sort.partition(" ")[::2]
        if sort_field not in BATCH_SORT_COLUMNS or sort_order not in ("asc", "desc"):
            sort_field, sort_order = self.DEFAULT_SORT.split()

        total, rows = Batch.list_summaries(
            status=status,
            name=name,
            sort=sort_field,
            order=sort_order,
            limit=limit,
            offset=(page - 1) * limit,
        )

        return render_template(
            "batch_import_list",
            rows=rows,
            page=page,
            total_pages=math.ceil(total / limit),
            status=status,
            name_query=name,
            statuses=IMPORT_ITEM_STATUSES,
            sort_field=sort_field,
            sort_order=sort_order,
            default_sort=self.DEFAULT_SORT,
        )


class BatchImportRetryFailed(delegate.page):
    """Re-queue the failed items of `batch_id` as `pending`. Admins only."""

    path = r"/imports/batches/retry_failed/(\d+)"

    def POST(self, batch_id):
        _require_admin()

        batch = db.select("import_batch", where="id=$batch_id", vars={"batch_id": int(batch_id)})
        if not batch:
            raise web.notfound()

        count = Batch(batch[0]).retry_failed()
        add_flash_message("success", ungettext("Re-queued %(count)d failed item.", "Re-queued %(count)d failed items.", count, count=count))
        return web.seeother(f"/imports/batches/{batch_id}")


class BatchImportPause(delegate.page):
    """Move the pending items of `batch_id` to `needs_review`; approving resumes them. Admins only."""

    path = r"/imports/batches/pause/(\d+)"

    def POST(self, batch_id):
        _require_admin()

        batch = db.select("import_batch", where="id=$batch_id", vars={"batch_id": int(batch_id)})
        if not batch:
            raise web.notfound()

        count = Batch(batch[0]).pause()
        add_flash_message("success", ungettext("Paused %(count)d pending item.", "Paused %(count)d pending items.", count, count=count))
        return web.seeother(f"/imports/batches/{batch_id}")


class BatchImportPendingView(delegate.page):
    """
    Old URL for the list of batches awaiting review.
    """

    path = r"/imports/batches/pending"

    def GET(self):
        query = [(k, v) for k, v in parse_qsl(web.ctx.query.lstrip("?"), keep_blank_values=True) if k != "status"]
        raise web.redirect("/imports/batches?" + urlencode([("status", "needs_review"), *query]))


class LegacyImportHomeRedirect(delegate.page):
    """
    Permanently redirect the retired ``/import`` landing to ``/imports`` (#14960),
    matching the ``/tasks`` and ``/merges`` naming. Only the UI landing moves; the
    import API at ``/api/import*`` is a different path prefix and is untouched.
    """

    path = r"/import"

    def GET(self):
        raise web.redirect("/imports" + (web.ctx.query or ""), "301 Moved Permanently")


class LegacyImportBatchRedirect(delegate.page):
    """
    Permanently redirect the retired ``/import/batch*`` UI paths to their new
    ``/imports/batches*`` homes (#14960). ``rest`` is whatever follows
    ``/import/batch`` (``""`` for the bare list, ``/new``, ``/5``,
    ``/approve/5``, ...), so every sub-path moves with a single rule.

    A GET uses 301; a POST (the approve/pause/retry_failed/new forms) uses 308 so
    the method and body survive the redirect for any external caller still hitting
    the old path. Internal templates already point at the new paths.

    This matches only ``/import/batch*`` -- the ``/api/import*`` API surface is a
    different prefix and is deliberately not touched.
    """

    path = r"/import/batch(/.*)?"

    def GET(self, rest):
        raise self._redirect(rest)

    def POST(self, rest):
        raise self._redirect(rest, status="308 Permanent Redirect")

    def _redirect(self, rest, status="301 Moved Permanently"):
        target = "/imports/batches" + (rest or "") + (web.ctx.query or "")
        return web.redirect(target, status)


class isbn_lookup(delegate.page):
    """The endpoint for /isbn"""

    path = r"/(?:isbn|ISBN)/(.{10,})"

    def GET(self, isbn: str):
        input = web.input(high_priority=False)
        isbn = isbn if isbn.upper().startswith("B") else canonical(isbn)
        high_priority = input.get("high_priority") == "true"
        if "high_priority" in web.ctx.env.get("QUERY_STRING"):
            web.ctx.env["QUERY_STRING"] = remove_high_priority(web.ctx.env.get("QUERY_STRING"))

        # Preserve the url type (e.g. `.json`) and query params
        ext = ""
        if web.ctx.encoding and web.ctx.path.endswith("." + web.ctx.encoding):
            ext = "." + web.ctx.encoding
        if web.ctx.env.get("QUERY_STRING"):
            ext += "?" + web.ctx.env["QUERY_STRING"]

        try:
            if ed := Edition.from_isbn(isbn_or_asin=isbn, high_priority=high_priority, allow_import=False):
                return web.found(ed.key + ext)
        except Exception as e:
            logger.error(e)
            return repr(e)

        web.ctx.status = "404 Not Found"
        return render.notfound(web.ctx.path, create=False)


class bookpage(delegate.page):
    """
    Load an edition bookpage by identifier: isbn, oclc, lccn, or ia (ocaid).
    otherwise, return a 404.
    """

    path = r"/(oclc|lccn|ia|OCLC|LCCN|IA)/([^/]*)(/.*)?"

    def GET(self, key, value, suffix=""):
        key = key.lower()

        if key == "oclc":
            key = "oclc_numbers"
        elif key == "ia":
            key = "ocaid"

        if key != "ocaid":  # example: MN41558ucmf_6
            value = value.replace("_", " ")

        if web.ctx.encoding and web.ctx.path.endswith("." + web.ctx.encoding):
            ext = "." + web.ctx.encoding
        else:
            ext = ""

        if web.ctx.env.get("QUERY_STRING"):
            ext += "?" + web.ctx.env["QUERY_STRING"]

        q = {"type": "/type/edition", key: value}

        result = site.get().things(q)

        if result:
            return web.found(result[0] + ext)
        elif key == "ocaid":
            # Try a range of ocaid alternatives:
            ocaid_alternatives = [
                {"type": "/type/edition", "source_records": "ia:" + value},
                {"type": "/type/volume", "ia_id": value},
            ]
            for q in ocaid_alternatives:
                result = site.get().things(q)
                if result:
                    return web.found(result[0] + ext)

            # Perform import, if possible
            from openlibrary import accounts
            from openlibrary.plugins.importapi.code import BookImportError, ia_importapi

            with accounts.RunAs("ImportBot"):
                try:
                    ia_importapi.ia_import(value, require_marc=True)
                except BookImportError:
                    logger.exception("Unable to import ia record")

            # Go the the record created, or to the dummy ia-wrapper record
            return web.found("/books/ia:" + value + ext)

        web.ctx.status = "404 Not Found"
        return render.notfound(web.ctx.path, create=False)


delegate.media_types["application/rdf+xml"] = "rdf"


class rdf(delegate.mode):
    name = "view"
    encoding = "rdf"

    def GET(self, key):
        page = site.get().get(key)
        if not page:
            raise web.notfound("")
        else:
            from infogami.utils import template

            try:
                result = template.typetemplate("rdf")(page)
            except:
                raise web.notfound("")
            else:
                return delegate.RawText(result, content_type="application/rdf+xml; charset=utf-8")


delegate.media_types[" application/atom+xml;profile=opds"] = "opds"


class opds(delegate.mode):
    name = "view"
    encoding = "opds"

    def GET(self, key):
        page = site.get().get(key)
        if not page:
            raise web.notfound("")
        else:
            from openlibrary.plugins.openlibrary import opds

            try:
                result = opds.OPDSEntry(page).to_string()
            except:
                raise web.notfound("")
            else:
                return delegate.RawText(result, content_type=" application/atom+xml;profile=opds")


delegate.media_types["application/marcxml+xml"] = "marcxml"


class marcxml(delegate.mode):
    name = "view"
    encoding = "marcxml"

    def GET(self, key):
        page = site.get().get(key)
        if page is None or page.type.key != "/type/edition":
            raise web.notfound("")
        else:
            from infogami.utils import template

            try:
                result = template.typetemplate("marcxml")(page)
            except:
                raise web.notfound("")
            else:
                return delegate.RawText(result, content_type="application/marcxml+xml; charset=utf-8")


delegate.media_types["text/x-yaml"] = "yml"


class _yaml(delegate.mode):
    name = "view"
    encoding = "yml"

    def GET(self, key):
        d = self.get_data(key)

        if web.input(text="false").text.lower() == "true":
            web.header("Content-Type", "text/plain; charset=utf-8")
        else:
            web.header("Content-Type", "text/x-yaml; charset=utf-8")

        raise web.ok(self.dump(d))

    def get_data(self, key):
        i = web.input(v=None)
        v = safeint(i.v, None)
        data = {"key": key, "revision": v}
        try:
            d = api.request("/get", data=data)
        except client.ClientException as e:
            if e.json:
                msg = self.dump(json.loads(e.json))
            else:
                msg = str(e)
            raise web.HTTPError(e.status, data=msg)

        return json.loads(d)

    def dump(self, d):

        return yaml.safe_dump(d, indent=4, allow_unicode=True, default_flow_style=False)

    def load(self, data):

        return yaml.safe_load(data)


class _yaml_edit(_yaml):
    name = "edit"
    encoding = "yml"

    def is_admin(self):
        u = delegate.context.user
        return u and u.is_super_librarian_or_higher()

    def GET(self, key):
        # only allow admin users to edit yaml
        if not self.is_admin():
            return render.permission_denied(key, "Permission Denied")

        try:
            d = self.get_data(key)
        except web.HTTPError:
            if web.ctx.status.lower() == "404 not found":
                d = {"key": key}
            else:
                raise
        return render.edit_yaml(key, self.dump(d))

    def POST(self, key):
        # only allow admin users to edit yaml
        if not self.is_admin():
            return render.permission_denied(key, "Permission Denied")

        i = web.input(body="", _comment=None)

        if "_save" in i:
            d = self.load(i.body)
            p = site.get().new(key, d)
            try:
                p._save(i._comment, action="edit-yaml")
            except (client.ClientException, ValidationException) as e:
                add_flash_message("error", str(e))
                return render.edit_yaml(key, i.body)
            raise web.seeother(key + ".yml")
        elif "_preview" in i:
            add_flash_message("Preview not supported")
            return render.edit_yaml(key, i.body)
        else:
            add_flash_message("unknown action")
            return render.edit_yaml(key, i.body)


def _get_user_root():
    user_root = infogami.config.get("infobase", {}).get("user_root", "/user")
    return user_root.removesuffix("/")


def _get_bots():
    bots = site.get().store.values(type="account", name="bot", value="true")
    user_root = _get_user_root()
    return [user_root + "/" + account["username"] for account in bots]


def _get_members_of_group(group_key):
    """Returns keys of all members of the group identifier by group_key."""
    usergroup = site.get().get(group_key) or {}
    return [m.key for m in usergroup.get("members", [])]


def can_write():
    """
    Any user with bot flag set can write.
    For backward-compatability, all admin users and people in api usergroup are also allowed to write.
    """
    user_key = delegate.context.user and delegate.context.user.key
    bots = _get_members_of_group("/usergroup/api") + _get_members_of_group("/usergroup/admin") + _get_bots()
    return user_key in bots


# overwrite the implementation of can_write in the infogami API plugin with this one.
api.can_write = can_write


class Forbidden(web.HTTPError):
    def __init__(self, msg=""):
        web.HTTPError.__init__(self, "403 Forbidden", {}, msg)


class BadRequest(web.HTTPError):
    def __init__(self, msg=""):
        web.HTTPError.__init__(self, "400 Bad Request", {}, msg)


class new:
    """API to create new author/edition/work/publisher/series."""

    def prepare_query(self, query):
        """
        Add key to query and returns the key.
        If query is a list multiple queries are returned.
        """
        if isinstance(query, list):
            return [self.prepare_query(q) for q in query]
        else:
            type = query["type"]
            if isinstance(type, dict):
                type = type["key"]
            query["key"] = site.get().new_key(type)
            return query["key"]

    def verify_types(self, query):
        if isinstance(query, list):
            for q in query:
                self.verify_types(q)
        else:
            if "type" not in query:
                raise BadRequest("Missing type")
            type = query["type"]
            if isinstance(type, dict):
                if "key" not in type:
                    raise BadRequest("Bad Type: " + json.dumps(type))
                type = type["key"]

            if type not in [
                "/type/author",
                "/type/edition",
                "/type/work",
                "/type/series",
                "/type/publisher",
                "/type/tag",
            ]:
                raise BadRequest("Bad Type: " + json.dumps(type))

    def POST(self):
        if not can_write():
            raise Forbidden("Permission Denied.")

        try:
            query = json.loads(web.data())
            h = api.get_custom_headers()
            comment = h.get("comment")
            action = h.get("action")
        except Exception as e:
            raise BadRequest(str(e))

        self.verify_types(query)
        keys = self.prepare_query(query)

        try:
            if not isinstance(query, list):
                query = [query]
            site.get().save_many(query, comment=comment, action=action)
        except client.ClientException as e:
            raise BadRequest(str(e))

        return json.dumps(keys)


api and api.add_hook("new", new)


@public
def changequery(query=None, _path=None, **kw):
    if query is None:
        query = web.input(_method="get", _unicode=False)
    for k, v in kw.items():
        if v is None:
            query.pop(k, None)
        else:
            query[k] = v

    query = {k: [web.safestr(s) for s in v] if isinstance(v, list) else web.safestr(v) for k, v in query.items()}
    out = _path or web.ctx.get("readable_path", web.ctx.path)
    if query:
        out += "?" + urllib.parse.urlencode(query, doseq=True)
    return out


# Hack to limit recent changes offset.
# Large offsets are blowing up the database.

import urllib

from infogami.core.db import get_recent_changes as _get_recentchanges


@public
def get_recent_changes(*a, **kw):
    if "offset" in kw and kw["offset"] > 5000:
        return []
    else:
        return _get_recentchanges(*a, **kw)


def save_error():
    t = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    name = "%04d-%02d-%02d/%02d%02d%02d%06d" % (
        t.year,
        t.month,
        t.day,
        t.hour,
        t.minute,
        t.second,
        t.microsecond,
    )

    path = infogami.config.get("errorlog", "errors") + "/" + name + ".html"
    dir = os.path.dirname(path)
    if not os.path.exists(dir):
        os.makedirs(dir)

    error = web.safestr(web.djangoerror())
    with open(path, "w") as file:
        file.write(error)

    print("error saved to", path, file=web.debug)
    return name


def internalerror():
    name_webpy_error = save_error()

    exception_type, exception_value, _ = sys.exc_info()

    # TODO: move this stats stuff to plugins\openlibrary\stats.py
    # Can't have sub-metrics, so can't add more info
    openlibrary.core.stats.increment("ol.internal-errors")
    increment_error_count("ol.internal-errors-segmented")

    # TODO: move this to plugins\openlibrary\sentry.py
    from openlibrary.plugins.openlibrary.sentry import sentry

    sentry_event_id: str | None = None
    if sentry.enabled:
        sentry_event_id = sentry.capture_exception_webpy()

    if get_ol_env().LOCAL_DEV or features.is_enabled("debug"):
        raise web.debugerror()
    else:
        msg = render.site(
            render.internalerror(
                name_webpy_error,
                sentry_event_id,
                etype=exception_type,
                evalue=exception_value,
            )
        )
        raise web.internalerror(web.safestr(msg))


delegate.app.internalerror = internalerror
delegate.add_exception_hook(save_error)


class memory(delegate.page):
    path = "/debug/memory"

    def GET(self):
        import guppy

        h = guppy.hpy()
        return delegate.RawText(str(h.heap()))


def get_supported_languages() -> dict[str, dict[str, str]]:
    """Languages offered in the site's language menu, in menu order.

    Latin-script names come first, alphabetically by native name, then the other scripts grouped together.

    openlibrary/i18n/test_language_menu.py fails when a translated language is missing here;
    add it, or list it in that test's NOT_IN_MENU with a reason.
    """
    return {
        "az": {"code": "az", "localized": _("Azerbaijani"), "native": "Azərbaycanca"},
        "id": {"code": "id", "localized": _("Indonesian"), "native": "Bahasa Indonesia"},
        "ca": {"code": "ca", "localized": _("Catalan"), "native": "Català"},
        "cs": {"code": "cs", "localized": _("Czech"), "native": "Čeština"},
        "de": {"code": "de", "localized": _("German"), "native": "Deutsch"},
        "en": {"code": "en", "localized": _("English"), "native": "English"},
        "es": {"code": "es", "localized": _("Spanish"), "native": "Español"},
        "tl": {"code": "tl", "localized": _("Filipino"), "native": "Filipino"},
        "fr": {"code": "fr", "localized": _("French"), "native": "Français"},
        "hr": {"code": "hr", "localized": _("Croatian"), "native": "Hrvatski"},
        "it": {"code": "it", "localized": _("Italian"), "native": "Italiano"},
        "nl": {"code": "nl", "localized": _("Dutch"), "native": "Nederlands"},
        "pl": {"code": "pl", "localized": _("Polish"), "native": "Polski"},
        "pt": {"code": "pt", "localized": _("Portuguese"), "native": "Português"},
        "ro": {"code": "ro", "localized": _("Romanian"), "native": "Română"},
        "sc": {"code": "sc", "localized": _("Sardinian"), "native": "Sardu"},
        "sq": {"code": "sq", "localized": _("Albanian"), "native": "Shqip"},
        "sl": {"code": "sl", "localized": _("Slovenian"), "native": "Slovenščina"},
        "sv": {"code": "sv", "localized": _("Swedish"), "native": "Svenska"},
        "tr": {"code": "tr", "localized": _("Turkish"), "native": "Türkçe"},
        "ru": {"code": "ru", "localized": _("Russian"), "native": "Русский"},
        "uk": {"code": "uk", "localized": _("Ukrainian"), "native": "Українська"},
        "ar": {"code": "ar", "localized": _("Arabic"), "native": "العربية"},
        "hi": {"code": "hi", "localized": _("Hindi"), "native": "हिंदी"},
        "mr": {"code": "mr", "localized": _("Marathi"), "native": "मराठी"},
        "bn": {"code": "bn", "localized": _("Bengali"), "native": "বাংলা"},
        "as": {"code": "as", "localized": _("Assamese"), "native": "অসমীয়া"},
        "te": {"code": "te", "localized": _("Telugu"), "native": "తెలుగు"},
        "kn": {"code": "kn", "localized": _("Kannada"), "native": "ಕನ್ನಡ"},
        "zh": {"code": "zh", "localized": _("Chinese"), "native": "中文"},
        "ja": {"code": "ja", "localized": _("Japanese"), "native": "日本語"},
        "ko": {"code": "ko", "localized": _("Korean"), "native": "한국어"},
    }


def is_bot():
    """Check if the current request is from a bot."""
    return req_context.get().is_bot


@public
def is_recognized_bot():
    # Reads from the request-scoped ContextVar set by set_context_from_legacy_web_py()
    # (web.py) or set_context_from_fastapi() — the web.py equivalent of web.ctx.
    return req_context.get().is_recognized_bot


def setup_template_globals():
    # must be imported here, otherwise silently messes up infogami's import execution
    # order, resulting in random errors like the the /account/login.json endpoint
    # defined in accounts.py being ignored, and using the infogami endpoint instead.
    from openlibrary.book_providers import (
        get_best_edition,
        get_book_provider,
        get_book_provider_by_name,
        get_cover_url,
    )
    from openlibrary.core.source_records import get_source_html, get_source_record
    from openlibrary.plugins.upstream.loan_status import LoanStatus
    from openlibrary.plugins.worksearch.results import build_search_result_row

    web.template.Template.globals.update(
        {
            "cookies": web.cookies,
            "next": next,
            "sorted": sorted,
            "zip": zip,
            "hash": hash,
            "urlquote": quote,
            "isbn_13_to_isbn_10": isbn_13_to_isbn_10,
            "random": random.Random(),
            "get_lang": lambda: web.ctx.lang,
            "get_supported_languages": get_supported_languages,
            "ceil": math.ceil,
            "get_best_edition": get_best_edition,
            "get_book_provider": get_book_provider,
            "get_book_provider_by_name": get_book_provider_by_name,
            "LoanStatus": LoanStatus,
            "build_search_result_row": build_search_result_row,
            "get_cover_url": get_cover_url,
            "render_jinja_template": render_jinja_template,
            "render_jinja_macro": render_jinja_macro,
            "get_source_record": get_source_record,
            "get_source_html": get_source_html,
            "get_sentry": get_sentry,
            "get_ol_env": get_ol_env,
            "get_deployment_name": get_deployment_name,
            # bad use of globals
            "is_bot": is_bot,
            "time": time,
            "input": web.input,
        }
    )


def setup_context_defaults():
    from infogami.utils import context

    context.defaults.update(
        {
            "features": [],
            "user": None,
            "MAX_VISIBLE_BOOKS": 5,
        }
    )


def setup():
    from openlibrary.plugins.importapi import import_ui
    from openlibrary.plugins.openlibrary import (
        authors,
        contribute,
        design,
        events,
        home,
        imports_portal,
        partials,
        sentry,
        stats,
        status,
    )

    template.load_templates("openlibrary/plugins/openlibrary", lazy=True)
    macro.load_macros("openlibrary/plugins/openlibrary", lazy=True)
    i18n.load_strings("openlibrary/plugins/openlibrary")

    # Infogami wraps every page in its Templetor ``site`` template; serve
    # the site layout from Jinja instead.
    template.render.add_source({"site": SiteLayoutTemplate()})

    sentry.setup()
    home.setup()
    design.setup()
    imports_portal.setup()
    contribute.setup()
    stats.setup()
    events.setup()
    status.setup()
    authors.setup()
    partials.setup()
    import_ui.setup()

    from openlibrary.plugins.openlibrary import (
        api,  # noqa: F401 side effects may be needed
        librarian_dashboard,  # noqa: F401 import required
    )

    delegate.app.add_processor(web.unloadhook(stats.stats_hook))
    delegate.app.add_processor(processors.CookieValidationProcessor())

    setup_context_defaults()
    setup_template_globals()
    setup_requests()


setup()
