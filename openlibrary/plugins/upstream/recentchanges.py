"""New recentchanges implementation.

This should go into infogami.
"""

import datetime as dt
import json
import logging
import math

import web
import yaml

from infogami.infobase import client
from infogami.plugins.api import code as api_code
from infogami.utils import delegate
from infogami.utils.view import (
    add_flash_message,
    public,
    render,
    render_template,
    safeint,
)  # TODO: unused import?
from openlibrary.accounts import get_current_user
from openlibrary.i18n import gettext as _
from openlibrary.plugins.upstream.utils import get_changes
from openlibrary.utils import dateutil
from openlibrary.utils.request_context import site

MAX_LIMIT = 1000
MAX_OFFSET = 10000
OFFSET_TOO_LARGE_MESSAGE = "offset must not exceed 10000; use the end parameter to page further back."


def validate_pagination(limit, offset, default_limit=100):
    """Return clamped (limit, offset) ints, or web.badrequest when offset is too large."""
    limit = safeint(limit, default_limit)
    offset = safeint(offset, 0)
    if offset > MAX_OFFSET:
        return web.badrequest(OFFSET_TOO_LARGE_MESSAGE)
    return min(max(limit, 0), MAX_LIMIT), max(offset, 0)


@public
def recentchanges(query):
    return site.get().recentchanges(query)


class api_recentchanges(api_code.recentchanges):
    path = "/recentchanges"
    encoding = "json"

    @api_code.jsonapi
    def GET(self):
        i = web.input(query=None)
        raw_query = i.pop("query")
        query = None
        if raw_query:
            try:
                parsed = json.loads(raw_query)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                query = parsed

        if query is None:
            if raw_query:
                return api_code.request("/_recentchanges", data={"query": raw_query})
            query = api_code.make_query(i, required_keys=["key", "type", "author", "ip", "offset", "limit", "bot"])

        pagination = validate_pagination(query.get("limit"), query.get("offset"), default_limit=MAX_LIMIT)
        if isinstance(pagination, web.HTTPError):
            raise pagination
        query["limit"], query["offset"] = pagination
        return api_code.request("/_recentchanges", data={"query": json.dumps(query)})


class index2(delegate.page):
    path = "/recentchanges"

    def GET(self):
        return index().render()


class index(delegate.page):
    path = "/recentchanges(/[^/0-9][^/]*)"

    def GET(self, kind):
        return self.render(kind=kind)

    def render(self, date=None, kind=None):
        query = {}

        if date:
            begin_date, end_date = dateutil.parse_daterange(date)
            query["begin_date"] = begin_date.isoformat()
            query["end_date"] = end_date.isoformat()

        if kind:
            query["kind"] = kind and kind.strip("/")

        if web.ctx.encoding in ["json", "yml"]:
            return self.handle_encoding(query, web.ctx.encoding)

        return render_template("recentchanges/index", query)

    def handle_encoding(self, query, encoding):
        i = web.input(bot="", limit=100, offset=0, text="false", author="", begin="", end="")

        # The bot stuff is handled in the template for the regular path.
        # We need to handle it here for api.
        if i.bot.lower() == "true":
            query["bot"] = True
        elif i.bot.lower() == "false":
            query["bot"] = False

        # Handle author query parameter
        if i.author:
            query["author"] = i.author

        # begin and end narrow the window below a day and replace the path's range
        try:
            for parameter, query_key in ((i.begin, "begin_date"), (i.end, "end_date")):
                if parameter:
                    timestamp = dt.datetime.fromisoformat(parameter)
                    if timestamp.tzinfo is not None:
                        timestamp = timestamp.astimezone(dt.UTC).replace(tzinfo=None)
                    query[query_key] = timestamp.isoformat()
        except ValueError, OverflowError:
            return web.badrequest("begin and end must be ISO 8601 timestamps.")

        # constrain limit and offset for performance reasons
        pagination = validate_pagination(i.limit, i.offset)
        if isinstance(pagination, web.HTTPError):
            return pagination
        query["limit"], query["offset"] = pagination

        result = [c.dict() for c in site.get().recentchanges(query)]

        if encoding == "json":
            response = json.dumps(result)
            content_type = "application/json"
        elif encoding == "yml":
            response = self.yaml_dump(result)
            content_type = "text/x-yaml"
        else:
            response = ""
            content_type = "text/plain"

        if i.text.lower() == "true":
            web.header("Content-Type", "text/plain")
        else:
            web.header("Content-Type", content_type)

        return delegate.RawText(response)

    def yaml_dump(self, d):
        return yaml.safe_dump(d, indent=4, allow_unicode=True, default_flow_style=False)


class index_with_date(index):
    path = r"/recentchanges/(\d\d\d\d(?:/\d\d)?(?:/\d\d)?)(/[^/]*)?"

    def GET(self, date, kind):
        date = date.replace("/", "-")
        return self.render(kind=kind, date=date)


class recentchanges_redirect(delegate.page):
    path = r"/recentchanges/goto/(\d+)"

    def GET(self, id):
        id = int(id)
        change = site.get().get_change(id)
        if not change:
            web.ctx.status = "404 Not Found"
            return render.notfound(web.ctx.path)

        raise web.found(change.url())


class recentchanges_view(delegate.page):
    path = r"/recentchanges/\d\d\d\d/\d\d/\d\d/[^/]*/(\d+)"

    def get_change_url(self, change):
        t = change.timestamp
        return "/recentchanges/%04d/%02d/%02d/%s/%s" % (
            t.year,
            t.month,
            t.day,
            change.kind,
            change.id,
        )

    def GET(self, id):
        id = int(id)
        change = site.get().get_change(id)
        if not change:
            web.ctx.status = "404 Not Found"
            return render.notfound(web.ctx.path)

        if web.ctx.encoding == "json":
            return self.render_json(change)

        path = self.get_change_url(change)
        if path != web.ctx.path:
            raise web.redirect(path)
        else:
            kind = "merge" if change.kind.startswith("merge-") else change.kind
            tname = "recentchanges/" + kind + "/view"
            if tname in render:
                return render_template(tname, change)
            else:
                return render_template("recentchanges/default/view", change)

    def render_json(self, change):
        return delegate.RawText(json.dumps(change.dict()), content_type="application/json")

    # Required for reverting changesets
    def POST(self, id):
        if not (user := get_current_user()) or not user.is_super_librarian_or_higher():
            raise web.unauthorized()
        id = int(id)
        change = site.get().get_change(id)
        if not change:
            web.ctx.status = "404 Not Found"
            return render.notfound(web.ctx.path)
        if undo_error := change.get_undo_error():
            # The undo's save would be rejected by infobase validation, e.g.
            # because pre-merge records reference authors that have since been
            # merged into other authors. See internetarchive/openlibrary#5664.
            add_flash_message("error", undo_error)
        else:
            try:
                change._undo()
            except client.ClientException as e:
                # Fallback for failures the pre-check can't anticipate. The
                # infobase write is atomic, so nothing was partially undone.
                logging.getLogger("openlibrary").exception("Failed to undo changeset %s: %s", id, e)
                add_flash_message("error", _("This change could not be undone automatically."))
        raise web.seeother(change.url())


class history(delegate.mode):
    def GET(self, path):
        page = site.get().get(path)
        if not page:
            raise web.seeother(path)
        i = web.input(page=1)
        limit = 20
        # Clamp so legacy ?page=0 links resolve to the first page instead of a negative offset.
        page_num = max(1, safeint(i.page))
        offset = (page_num - 1) * limit
        history = get_changes({"key": path, "limit": limit, "offset": offset})
        # page.revision is the total number of saved revisions (infogami bumps it on every save).
        total_pages = math.ceil(page.revision / limit)
        return render.history(page, history, page_num, total_pages)
