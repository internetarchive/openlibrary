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

# The chart's range choices, in days (see recentchanges_chart.js), which the list below it also follows.
LIST_RANGES = {7, 28, 90, 182, 365}
MAX_LIST_KINDS = 30
MAX_LIST_IDS = 500


def parse_list_filters(days: str = "", bot: str = "", kinds: str = "", changes: str | None = None) -> web.storage:
    """The chart's settings from the URL that also narrow the change list under it.

    `changes` lists ids of changes to show instead, which the chart sends for a text search's matches.
    """
    query = {}
    if (range_days := safeint(days, 0)) in LIST_RANGES:
        query["begin_date"] = (dt.datetime.now(dt.UTC).date() - dt.timedelta(days=range_days - 1)).isoformat()
    ids = None
    if changes is not None:
        ids = [int(id) for id in changes.split(",") if id.isdigit()][:MAX_LIST_IDS]
    return web.storage(
        query=query,
        bot={"humans": False, "bots": True}.get(bot),
        kinds=[kind for kind in kinds.split(",") if kind][:MAX_LIST_KINDS],
        ids=ids,
    )


@public
def get_recentchanges_list_filters(page_kind: str | None = None) -> web.storage:
    """`parse_list_filters` for the current web.py request. A page of one kind has no kinds to filter."""
    i = web.input(range="", bot="", kinds="", changes=None)
    return parse_list_filters(i.range, i.bot, "" if page_kind else i.kinds, i.changes)


@public
def get_recentchanges_list(query: dict, kinds: list[str] | None = None, ids: list[int] | None = None, limit: int = 25, offset: int = 0) -> list:
    """The changes for a recentchanges list: those with `ids`, in that order, or else those matching `query` and any of `kinds`, newest first."""
    if ids is not None:
        changes = []
        for id in ids[offset : offset + limit]:
            try:
                changes.append(site.get().get_change(id))
            except client.ClientException:
                continue
        return changes
    if not kinds or len(kinds) == 1:
        return recentchanges(dict(query, limit=limit, offset=offset, **({"kind": kinds[0]} if kinds else {})))
    # Infobase filters on one kind at a time, so take enough of each kind's newest to fill this page, then merge
    merged = [change for kind in kinds for change in recentchanges(dict(query, kind=kind, limit=offset + limit, offset=0))]
    merged.sort(key=lambda change: change.timestamp, reverse=True)
    return merged[offset : offset + limit]


@public
def recentchanges(query):
    return site.get().recentchanges(query)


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

        # and limit and offset business too
        limit = safeint(i.limit, 100)
        offset = safeint(i.offset, 0)

        def constrain(value, low, high):
            if value < low:
                return low
            elif value > high:
                return high
            else:
                return value

        # constrain limit and offset for performance reasons
        limit = constrain(limit, 0, 1000)
        if offset > 10000:
            return web.badrequest("offset must not exceed 10000; use the end parameter to page further back.")
        offset = constrain(offset, 0, 10000)

        query["limit"] = limit
        query["offset"] = offset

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
