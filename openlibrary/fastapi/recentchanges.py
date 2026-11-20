"""`/recentchanges`: the change log's listing page.

The kind and date pages, the `.json` and `.yml` suffixes and the goto redirect stay with web.py
(`openlibrary/plugins/upstream/recentchanges.py`).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request

from openlibrary.accounts import get_current_user
from openlibrary.core.helpers import datestr, truncate
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.plugins.admin.code import get_blocked_ips
from openlibrary.plugins.upstream.recentchanges import get_recentchanges_list, parse_list_filters

PAGE_SIZE = 50

pages = APIRouter(route_class=SitePageRoute)


@pages.get("/recentchanges")
def recentchanges_index(
    request: Request,
    user: CurrentUserDep,
    page: Annotated[int, Query(ge=1)] = 1,
    ip: str | None = None,
    days: Annotated[str, Query(alias="range")] = "",
    bot: str = "",
    kinds: str = "",
    changes: str | None = None,
) -> SitePage:
    def url_with(**params: str | int) -> str:
        url = request.url.include_query_params(**params)
        return f"{url.path}?{url.query}"

    # The chart's filters, which the list under it follows. An IP's page has no chart.
    filters = parse_list_filters() if ip else parse_list_filters(days, bot, kinds, changes)

    def list_changes(bot: bool | None) -> list:
        query = {**filters.query, "bot": bot}
        return get_recentchanges_list({**query, "ip": ip} if ip else query, kinds=filters.kinds, limit=PAGE_SIZE, offset=(page - 1) * PAGE_SIZE)

    # An IP's changes, a search's matches and one side of the bot filter are one table; otherwise the humans', bots' and
    # everyone's changes get a tab each.
    if filters.ids is not None:
        tables = {"": get_recentchanges_list({}, ids=filters.ids, limit=len(filters.ids))}
    elif ip or filters.bot is not None:
        tables = {"": list_changes(filters.bot)}
    else:
        tables = {"#humans": list_changes(False), "#bots": list_changes(True), "#all": list_changes(None)}

    # The shell's user has no admin flag, so only logged-in visitors pay for this second lookup.
    full_user = get_current_user() if user else None
    is_admin = bool(full_user and full_user.is_admin())
    body = render_jinja_template(
        "recentchanges/index.html.jinja",
        tables=tables,
        page_number=page,
        page_size=PAGE_SIZE,
        paginate=filters.ids is None,
        url_with=url_with,
        ip=ip,
        is_admin=is_admin,
        is_librarian=bool(user and user.is_librarian),
        blocked_ips=get_blocked_ips() if is_admin else [],
        datestr=datestr,
        truncate=truncate,
    )
    return SitePage(body, page=PageMeta(title=_("Recent Changes")))
