"""`/tags` and `/tag/add`, the list of curated tags and the form that adds one."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response, status
from fastapi.responses import RedirectResponse

from openlibrary.accounts import get_current_user
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.plugins.upstream import addtag
from openlibrary.plugins.upstream.tag_dashboard import build_tag_dashboard
from openlibrary.utils.request_context import site

pages = APIRouter(route_class=SitePageRoute)


@pages.get("/tags")
def tags_index(
    tag_type: Annotated[str | None, Query(alias="type")] = None,
) -> SitePage:
    # TODO: Retire the web.py `tags_index` handler (it still serves /tags in
    # production) once production routes /tags here.
    tag_keys = site.get().things({"type": "/type/tag", "limit": addtag.TAG_DASHBOARD_LIMIT})
    tags = site.get().get_many(tag_keys) if tag_keys else []

    # The filter is applied in Python rather than in the query: the page needs
    # every type's count regardless, and the data carries types the editor's
    # TAG_TYPES list doesn't know about (e.g. the plural `genres`).
    dashboard = build_tag_dashboard(tags, truncated=len(tag_keys) == addtag.TAG_DASHBOARD_LIMIT)
    return SitePage(
        addtag.render_tags_index(dashboard=dashboard, tag_type=tag_type or None),
        page=PageMeta(title=_("Tags"), cssfile="tags"),
    )


@pages.get("/tag/add")
def add_tag(user: CurrentUserDep, name: str = "") -> Response:
    # TODO: Retire the web.py `addtag.GET` handler (it still serves /tag/add in
    # production) once production routes it here. The POST stays on web.py.
    if not user:
        return RedirectResponse("/account/login?redirect=/tag/add", status_code=status.HTTP_303_SEE_OTHER)

    # The shell's user has no curator flag, so only logged-in visitors pay for this second lookup.
    if not addtag.can_create_tag(get_current_user()):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Permission denied to add tags")

    return SitePage(
        addtag.render_tag_form(name=name),
        page=PageMeta(title=_("Add a tag"), robots="noindex,nofollow"),
    )
