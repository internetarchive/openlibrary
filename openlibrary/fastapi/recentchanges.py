"""`/recentchanges`: the change log's listing page and goto redirect.

The kind and date pages and the `.json` and `.yml` suffixes stay with web.py
(`openlibrary/plugins/upstream/recentchanges.py`).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import RedirectResponse

from openlibrary.accounts import get_current_user
from openlibrary.core.helpers import datestr, truncate
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.plugins.admin.code import get_blocked_ips
from openlibrary.utils.request_context import site

PAGE_SIZE = 50

pages = APIRouter(route_class=SitePageRoute)


@pages.get("/recentchanges")
def recentchanges_index(request: Request, user: CurrentUserDep, page: Annotated[int, Query(ge=1)] = 1, ip: str | None = None) -> SitePage:
    def url_with(**params: str | int) -> str:
        url = request.url.include_query_params(**params)
        return f"{url.path}?{url.query}"

    def changes(bot: bool | None) -> list:
        query = {"limit": PAGE_SIZE, "offset": (page - 1) * PAGE_SIZE, "bot": bot}
        return site.get().recentchanges({**query, "ip": ip} if ip else query)

    # An IP's changes are one table; otherwise the humans', bots' and everyone's changes get a tab each.
    tables = {"": changes(None)} if ip else {"#humans": changes(False), "#bots": changes(True), "#all": changes(None)}

    # The shell's user has no admin flag, so only logged-in visitors pay for this second lookup.
    full_user = get_current_user() if user else None
    is_admin = bool(full_user and full_user.is_admin())
    body = render_jinja_template(
        "recentchanges/index.html.jinja",
        tables=tables,
        page_number=page,
        page_size=PAGE_SIZE,
        url_with=url_with,
        ip=ip,
        is_admin=is_admin,
        blocked_ips=get_blocked_ips() if is_admin else [],
        datestr=datestr,
        truncate=truncate,
    )
    return SitePage(body, page=PageMeta(title=_("Recent Changes")))


@pages.get("/recentchanges/goto/{change_id}")
def recentchanges_goto(request: Request, change_id: str) -> Response:
    try:
        cid = int(change_id) if change_id.isdecimal() else None
    except ValueError:
        # Decimal strings can exceed Python's integer conversion limit.
        cid = None
    if cid is not None and (change := site.get().get_change(cid)):
        return RedirectResponse(change.url(), status_code=302)

    path = request.url.path
    user = get_current_user()
    edit_url = None
    if user and user.is_admin():
        url = request.url.include_query_params(m="edit")
        edit_url = f"{url.path}?{url.query}"
    return SitePage(
        render_jinja_template("notfound.html.jinja", path=path, edit_url=edit_url),
        page=PageMeta(title=_("%(path)s is not found", path=path)),
        status_code=404,
    )
