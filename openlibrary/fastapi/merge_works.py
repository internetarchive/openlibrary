"""`/works/merge`: the librarian work merge page."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status

from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.plugins.upstream.utils import vue_component_html

pages = APIRouter(route_class=SitePageRoute)


@pages.get("/works/merge")
def merge_works(user: CurrentUserDep, mrid: str | None = None, primary: str | None = None) -> SitePage:
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    if not user.is_librarian:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN)

    attrs = {"canmerge": "true" if user.is_super_librarian else "false"}
    if mrid:
        attrs["mrid"] = mrid
    if primary:
        attrs["primary"] = primary

    body = render_jinja_template("merge/works.html.jinja", attrs=attrs, vue_component_html=vue_component_html)
    return SitePage(body, page=PageMeta(title=_("Merge Works"), bodyclass=("full-width",)))
