"""`/recentchanges`: the change log's listing, its date and kind pages, and the goto redirect.

web.py serves these paths from `openlibrary/plugins/upstream/recentchanges.py`
and renders the same body, so its handlers can go once production routes the
paths here. The `.json` and `.yml` suffixes, and `Accept: application/json`,
keep answering with the change list on the same paths, as web.py's encoding
processor does.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Any
from urllib.parse import urlencode

import yaml
from fastapi import APIRouter, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from openlibrary.accounts import get_current_user
from openlibrary.core.helpers import datestr, truncate
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.site_page import SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.plugins.admin.code import get_blocked_ips
from openlibrary.utils import dateutil
from openlibrary.utils.request_context import site

PAGE_SIZE = 50
JSON_DEFAULT_LIMIT = 100
JSON_MAX_LIMIT = 1000
JSON_MAX_OFFSET = 10000

# The URL shapes web.py matches in `index`, `index_with_date` and
# `recentchanges_redirect`; the kind of a date page may start with a digit.
_DATE_RE = re.compile(r"^(?P<date>\d{4}(?:/\d{2})?(?:/\d{2})?)(?:/(?P<kind>[^/]*))?$")
_KIND_RE = re.compile(r"^[^/0-9][^/]*$")
_GOTO_RE = re.compile(r"^goto/(?P<id>\d+)$")

# web.py's notfound template hides its "Create it?" link for these paths.
_NO_CREATE_PREFIXES = ("/authors/", "/books/", "/works/", "/show-marc", "/account/")


class _NotFound(Exception):
    """A path or changeset the page answers with its 404 page."""


class RecentChangesForm(BaseModel):
    """The listing's query params.

    They stay strings because web.py falls back on a value it can't use
    (`safeint`), rather than rejecting the request.
    """

    page: str = "1"
    ip: str | None = None
    bot: str = ""
    limit: str = str(JSON_DEFAULT_LIMIT)
    offset: str = "0"
    text: str = "false"
    author: str = ""


@dataclass(frozen=True)
class ChangeTable:
    """One table of the listing: the changes, and the page links shown under it."""

    changes: list
    older_url: str | None
    newer_url: str | None
    hash: str


pages = APIRouter(route_class=SitePageRoute)


@pages.get("/recentchanges")
@pages.get("/recentchanges.json")
@pages.get("/recentchanges.yml")
def recentchanges_index(request: Request, form: Annotated[RecentChangesForm, Query()]) -> Response:
    return _serve(request, form, request.url.path[len("/recentchanges") :].strip("/"))


@pages.get("/recentchanges/{first}")
def recentchanges_one(first: str, request: Request, form: Annotated[RecentChangesForm, Query()]) -> Response:
    return _serve(request, form, first)


@pages.get("/recentchanges/{first}/{second}")
def recentchanges_two(first: str, second: str, request: Request, form: Annotated[RecentChangesForm, Query()]) -> Response:
    return _serve(request, form, f"{first}/{second}")


@pages.get("/recentchanges/{first}/{second}/{third}")
def recentchanges_three(first: str, second: str, third: str, request: Request, form: Annotated[RecentChangesForm, Query()]) -> Response:
    return _serve(request, form, f"{first}/{second}/{third}")


@pages.get("/recentchanges/{first}/{second}/{third}/{fourth}")
def recentchanges_four(first: str, second: str, third: str, fourth: str, request: Request, form: Annotated[RecentChangesForm, Query()]) -> Response:
    return _serve(request, form, f"{first}/{second}/{third}/{fourth}")


def _safeint(value: str, default: int = 0) -> int:
    try:
        return int(value)
    except ValueError, TypeError:
        return default


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(value, high))


def _accept_encoding(accept: str) -> str | None:
    """The response format the `Accept` header asks for, as web.py's `find_encoding` reads it."""
    best, best_q = None, -1.0
    for part in accept.split(","):
        media, *params = part.split(";")
        q = 1.0
        for param in params:
            if param.strip().startswith("q="):
                try:
                    q = float(param.strip()[2:])
                except ValueError:
                    q = 1.0
        if q > best_q:
            best, best_q = media.strip(), q
    return "json" if best == "application/json" else None


def _split_encoding(rest: str, accept: str) -> tuple[str, str | None]:
    for suffix, encoding in ((".json", "json"), (".yml", "yml")):
        if rest.endswith(suffix):
            return rest[: -len(suffix)], encoding
    return rest, _accept_encoding(accept)


def _check_date(date: str) -> None:
    try:
        dateutil.parse_daterange(date.replace("/", "-"))
    except ValueError:
        raise _NotFound from None


def _parse(rest: str) -> tuple[str | None, str | None, int | None]:
    """The kind, date and goto id of a path, as web.py's page patterns split it."""
    if not rest:
        return None, None, None
    if m := _GOTO_RE.match(rest):
        return None, None, int(m["id"])
    if m := _DATE_RE.match(rest):
        _check_date(m["date"])
        return m["kind"] or None, m["date"], None
    if _KIND_RE.match(rest):
        return rest, None, None
    raise _NotFound


def _base_query(date: str | None, kind: str | None) -> dict[str, Any]:
    query: dict[str, Any] = {}
    if date:
        begin_date, end_date = dateutil.parse_daterange(date.replace("/", "-"))
        query["begin_date"] = begin_date.isoformat()
        query["end_date"] = end_date.isoformat()
    if kind:
        query["kind"] = kind.strip("/")
    return query


def _serve(request: Request, form: RecentChangesForm, rest: str) -> Response:
    rest, encoding = _split_encoding(rest, request.headers.get("accept", ""))
    try:
        kind, date, change_id = _parse(rest)
    except _NotFound:
        return _not_found(request)

    if change_id is not None:
        if not (change := site.get().get_change(change_id)):
            return _not_found(request)
        return RedirectResponse(change.url(), status_code=status.HTTP_302_FOUND)

    query = _base_query(date, kind)
    if encoding:
        return _encoded(query, form, encoding)

    body = render_listing(query, request.url.path, request.query_params, homepath=request.scope.get("root_path", ""))
    return SitePage(body, page=PageMeta(title=_("Recent Changes")))


def _not_found(request: Request) -> SitePage:
    """The site's 404 page in the shell, as web.py's `render.notfound(path)` returns it."""
    path = request.url.path
    body = render_jinja_template(
        "notfound.html.jinja",
        path=path,
        create=not path.startswith(_NO_CREATE_PREFIXES),
        is_admin=_is_admin(),
        edit_url=_query_url(path, request.query_params, m="edit"),
        pages=None,
        homepath=request.scope.get("root_path", ""),
    )
    return SitePage(body, status_code=status.HTTP_404_NOT_FOUND, page=PageMeta(title=_("%(path)s is not found", path=path)))


def _encoded(query: dict[str, Any], form: RecentChangesForm, encoding: str) -> Response:
    params = dict(query)
    # The bot filter is handled in the template for the HTML page, and here for the API.
    if form.bot.lower() == "true":
        params["bot"] = True
    elif form.bot.lower() == "false":
        params["bot"] = False
    if form.author:
        params["author"] = form.author
    params["limit"] = _clamp(_safeint(form.limit, JSON_DEFAULT_LIMIT), 0, JSON_MAX_LIMIT)
    params["offset"] = _clamp(_safeint(form.offset, 0), 0, JSON_MAX_OFFSET)

    result = [change.dict() for change in site.get().recentchanges(params)]
    if encoding == "json":
        body, content_type = json.dumps(result), "application/json"
    else:
        body, content_type = yaml.safe_dump(result, indent=4, allow_unicode=True, default_flow_style=False), "text/x-yaml"
    if form.text.lower() == "true":
        content_type = "text/plain"
    return Response(body, headers={"content-type": content_type})


def _query_url(path: str, params: Mapping[str, Any], **changes: Any) -> str:
    query = dict(params)
    query.update({key: str(value) for key, value in changes.items()})
    return path + "?" + urlencode(query, doseq=True)


def _is_admin() -> bool:
    """Whether to draw admins' IP links, as `ctx.user.is_admin()` does for web.py.

    `ShellUser` carries the librarian roles but not admin, so this is the
    request's `User`, the same blocking lookup the shell does.
    """
    user = get_current_user()
    return bool(user and user.is_admin())


def render_listing(query: dict[str, Any], path: str, params: Mapping[str, Any], homepath: str = "") -> str:
    """The listing page body, which web.py's handler renders too while both servers serve the path."""
    page = max(_safeint(str(params.get("page", "1")), 1), 1)
    ip = params.get("ip") or None
    is_admin = _is_admin()

    def table(bot: bool | None, hash_: str) -> ChangeTable:
        changes = site.get().recentchanges({**query, "limit": PAGE_SIZE, "offset": (page - 1) * PAGE_SIZE, "bot": bot, **({"ip": ip} if ip else {})})
        return ChangeTable(
            changes=changes,
            older_url=_query_url(path, params, page=page + 1) if len(changes) == PAGE_SIZE else None,
            newer_url=_query_url(path, params, page=page - 1) if page > 1 else None,
            hash=hash_,
        )

    tables = [table(None, "")] if ip else [table(False, "#humans"), table(True, "#bots"), table(None, "#all")]

    nav_base = path
    # Take the kind off the end of the path: the sub navigation links stay on the date.
    if nav_base != "/recentchanges" and nav_base[-1] not in "0123456789":
        nav_base = nav_base.rsplit("/", 1)[0]

    return render_jinja_template(
        "recentchanges/index.html.jinja",
        breadcrumbs=_breadcrumbs(path),
        nav_items=[
            (nav_base + "/edit-book", _("Books Edited")),
            (nav_base + "/merge-authors", _("Author Merges")),
            (nav_base + "/merge-works", _("Work Merges")),
            (nav_base + "/add-book", _("Books Added")),
            (nav_base + "/add-cover", _("Covers Added")),
            (nav_base + "/lists", _("Lists")),
        ],
        selected_path=path,
        tables=tables,
        ip=ip,
        datestr=datestr,
        truncate=truncate,
        homepath=homepath,
        is_admin=is_admin,
        blocked_ips=get_blocked_ips() if is_admin else [],
        ip_url=lambda value: _query_url(path, params, ip=value),
    )


def _breadcrumbs(path: str) -> list[tuple[str, str | None]]:
    """The path as (label, link) pairs, the last one without a link, as the page's heading shows it."""
    crumbs: list[tuple[str, str | None]] = []
    partial = ""
    for segment in path.strip("/").split("/"):
        partial += "/" + segment
        crumbs.append((_("Recent Changes") if segment == "recentchanges" else segment, partial))
    if crumbs:
        crumbs[-1] = (crumbs[-1][0], None)
    return crumbs
