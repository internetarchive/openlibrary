from __future__ import annotations

import functools
from typing import Annotated, Literal, cast, get_args

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from openlibrary.core.helpers import commify
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta

# Must stay a runtime import: FastAPI resolves the Depends from this annotation,
# so moving it into a TYPE_CHECKING block would break the route.
from openlibrary.fastapi.search import SortLinksDep  # noqa: TC001
from openlibrary.fastapi.shared.site_page import SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.plugins.worksearch.languages import get_top_languages
from openlibrary.utils.request_context import get_request_lang


class Language(BaseModel):
    name: str
    key: str
    marc_code: str
    count: int
    ebook_edition_count: int


LanguageSort = Literal["count", "name", "ebook_edition_count"]

router = APIRouter()
pages = APIRouter(route_class=SitePageRoute)


@router.get("/languages.json", response_model=list[Language])
async def list_languages(
    request: Request,
    sort: Annotated[LanguageSort, Query(description="The field to sort by.")] = "count",
    limit: Annotated[int, Query(gt=0, description="The max number of results to return.")] = 15,
):
    """
    Get a list of the top languages, sorted by the specified criteria.
    """
    return await get_top_languages(limit=limit, user_lang=request.state.lang, sort=sort)


class LanguagesForm(BaseModel):
    """Query params for the /languages page."""

    sort: str = "count"


@pages.get("/languages")
async def languages_index(form: Annotated[LanguagesForm, Query()], sort_links: SortLinksDep) -> Response:
    # TODO: Retire the web.py `index` handler (it still serves /languages in
    # production) once production routes /languages here.
    if form.sort not in get_args(LanguageSort):
        # The body and content type web.py's web.badrequest() answers with.
        return HTMLResponse("Invalid sort parameter", status_code=400)
    sort = cast(LanguageSort, form.sort)
    user_lang = get_request_lang()
    body = render_jinja_template(
        "languages/index.html.jinja",
        languages=await get_top_languages(500, user_lang=user_lang, sort=sort),
        sort_menu=sort_links.menu(sort, scheme="languages", default_sort="count"),
        commify=functools.partial(commify, lang=user_lang),
    )
    return SitePage(body, page=PageMeta(title=_("Languages")))
