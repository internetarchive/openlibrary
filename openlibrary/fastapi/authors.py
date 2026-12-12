"""`/authors`, the authors landing page."""

from fastapi import APIRouter

from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.site_page import SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.plugins.worksearch.code import random_author_search_async

pages = APIRouter(route_class=SitePageRoute)


@pages.get("/authors")
async def authors(q: str = "") -> SitePage:
    # TODO: Retire the web.py `author` handler (it still serves /authors
    # in production) once production routes /authors here.
    body = render_jinja_template("authors/index.html.jinja", results=await random_author_search_async(), q=q)
    return SitePage(body, page=PageMeta(title=_("Authors")))
