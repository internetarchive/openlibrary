"""`/recentchanges`: the change log's listing page.

web.py serves the path from `openlibrary/plugins/upstream/recentchanges.py` and
renders the same body, so its handler can go once production routes the path
here. The kind and date pages, and the `.json` and `.yml` suffixes, stay with web.py.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request

from openlibrary.accounts import get_current_user
from openlibrary.core.helpers import datestr, truncate
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.site_page import SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.plugins.admin.code import get_blocked_ips
from openlibrary.utils.request_context import site

PAGE_SIZE = 50


@dataclass(frozen=True)
class ChangeTable:
    """One table of the listing: the changes, and the page links shown under it."""

    changes: list
    older_url: str | None
    newer_url: str | None
    hash: str


pages = APIRouter(route_class=SitePageRoute)


@pages.get("/recentchanges")
def recentchanges_index(request: Request) -> SitePage:
    body = render_listing({}, request.url.path, request.query_params, homepath=request.scope.get("root_path", ""))
    return SitePage(body, page=PageMeta(title=_("Recent Changes")))


def _safeint(value: str, default: int = 0) -> int:
    try:
        return int(value)
    except ValueError, TypeError:
        return default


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
