"""`/search`: the books search page.

The page body is built in ``openlibrary/plugins/worksearch/code.py`` from the values the
route passes.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response

from infogami.utils.view import safeint
from openlibrary.accounts import get_current_user
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.models import SolrInternalsParams
from openlibrary.fastapi.search import SearchNavDep, SortLinksDep  # noqa: TC001
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.fastapi.status import search_status
from openlibrary.plugins.openlibrary.librarian_dashboard import get_quality_criteria
from openlibrary.plugins.upstream.mybooks import get_reading_states_async
from openlibrary.plugins.worksearch.author_suggestion import derive_authors
from openlibrary.plugins.worksearch.code import (
    SEARCH_LIST_PARAMS,
    SEARCH_ROWS,
    SearchResponse,
    WorkSearchPageData,
    _run_work_search_async,
    prepare_search_input,
    render_work_search_body,
    search_param,
    search_q_list,
)
from openlibrary.plugins.worksearch.facets import work_search_title
from openlibrary.plugins.worksearch.schemes import InvalidSearchQueryError
from openlibrary.plugins.worksearch.series import get_series_totals_async
from openlibrary.settings import get_settings
from openlibrary.utils.request_context import req_context

pages = APIRouter(route_class=SitePageRoute)


def search_input(request: Request) -> dict[str, Any]:
    """The request's params.

    A repeated param of ``SEARCH_LIST_PARAMS`` keeps all its values; any other keeps its
    last, as ``web.input()``'s list defaults do.
    """
    params: dict[str, Any] = {key: [] for key in SEARCH_LIST_PARAMS}
    for key, value in request.query_params.multi_items():
        if key in SEARCH_LIST_PARAMS:
            params[key].append(value)
        else:
            params[key] = value
    return params


@pages.get("/search")
async def search_page(request: Request, user: CurrentUserDep, nav: SearchNavDep, sort_links: SortLinksDep) -> Response:
    # The handler has always redirected to the cleaned URL rather than render it, and
    # Edition.from_isbn blocks, so the whole check runs in a worker thread.
    params, redirect = await run_in_threadpool(prepare_search_input, search_input(request))
    if redirect is not None:
        return RedirectResponse(redirect, status_code=status.HTTP_303_SEE_OTHER)

    param = search_param(params)
    page = max(safeint(param.get("page", 1), 1), 1)
    sort = param.get("sort")

    # Exposes the Solr query internals to admins debugging a search; off outside local dev.
    solr_internals_params = SolrInternalsParams.model_validate(dict(params)) if get_settings().expose_solr_internals_params else None

    search_response = SearchResponse(facet_counts=None, sort="", docs=[], num_found=0, solr_select="")
    works, readable_count = [], None
    if param:
        try:
            search_response, works, readable_count = await _run_work_search_async(
                param, rows=SEARCH_ROWS, page=page, sort=sort, solr_internals_params=solr_internals_params
            )
        except InvalidSearchQueryError as e:
            search_response.invalid_query = str(e)

    # Surface an author row above the results when the query names the author of one of the
    # top works. No extra Solr round-trip: it reuses the docs this search already returned.
    q_param = " ".join(search_q_list(params))
    author_suggestions = derive_authors(search_response.docs, q_param)
    # One reading-state lookup for the page, awaited rather than bridged: the sync version
    # waits on async_bridge's loop thread and stalls this worker for the round trip.
    reading_states = await get_reading_states_async(user, works)
    series_totals = await get_series_totals_async(works)

    # ShellUser.is_librarian is librarian-or-higher, the same check the dashboard, the
    # Solr editions toggle and the row extras need. Only super-librarians or admins
    # can be admins, so only they get the admin check.
    is_librarian = bool(user and user.is_librarian)
    # The page's one blocking lookup: an infobase request for the full reader. With it
    # loaded, building and rendering the rows look nothing up (search rows don't check loans).
    reader = get_current_user() if user else None
    is_admin = bool(user and user.is_super_librarian and reader and reader.is_admin())

    body = render_work_search_body(
        WorkSearchPageData(
            q=str(params.get("q") or ""),
            q_param=q_param,
            search_response=search_response,
            works=works,
            param=param,
            page=page,
            rows=SEARCH_ROWS,
            readable_count=readable_count,
            author_suggestions=author_suggestions,
            reading_states=reading_states,
            user=reader,
            layout=layout if (layout := request.query_params.get("layout")) is not None else (request.cookies.get("LBL") or "details"),
            nav=nav,
            sort_menu=sort_links.menu(search_response.sort, scheme="works"),
            quality_criteria=get_quality_criteria() if is_librarian else [],
            is_librarian=is_librarian,
            is_admin=is_admin,
            has_solr_editions_enabled=req_context.get().solr_editions,
            debug=bool(params.get("debug")),
            debug_fulltext=bool(params.get("debug_fulltext")),
            # Librarians are the ones who notice when an edit is slow to reach search.
            search_status=await search_status() if is_librarian else None,
            series_totals=series_totals,
        )
    )
    return SitePage(
        body,
        page=PageMeta(title=work_search_title(param, search_response.facet_counts), bodyclass=("search-page",)),
        status_code=status.HTTP_400_BAD_REQUEST if search_response.invalid_query else status.HTTP_200_OK,
    )
