"""`/search`: the books search page.

The page body is built in ``openlibrary/plugins/worksearch/code.py`` from the same values
web.py's handler passes, so both servers render the same page while both serve the path.
The result rows still render through web.py's ``SearchResultsWork`` macro; ``render_search_rows``
in that module is the one place that bridges them.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response

from openlibrary.accounts import get_current_user
from openlibrary.core.env import get_ol_env
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.models import SolrInternalsParams
from openlibrary.fastapi.search import SearchNav, SortLinksDep
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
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
from openlibrary.utils.request_context import req_context

pages = APIRouter(route_class=SitePageRoute)


def search_input(request: Request) -> dict[str, Any]:
    """The request's params as web.py's handler reads them.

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


def results_layout(request: Request) -> str:
    """The layout the results show in: ``?layout=``, then the remembered LBL cookie, else the list."""
    if (layout := request.query_params.get("layout")) is not None:
        return layout
    return request.cookies.get("LBL") or "details"


def page_number(value: Any) -> int:
    """The requested page, at least the first, for a value the page can't use (``?page=abc``)."""
    try:
        return max(int(value or 1), 1)
    except TypeError, ValueError:
        return 1


@pages.get("/search/")
def search_trailing_slash(request: Request) -> RedirectResponse:
    """One URL per page, as infogami's path_processor has it on web.py."""
    query = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(f"/search{query}", status_code=status.HTTP_303_SEE_OTHER)


@pages.get("/search")
async def search_page(request: Request, user: CurrentUserDep, sort_links: SortLinksDep) -> Response:
    # The handler has always redirected to the cleaned URL rather than render it, and
    # Edition.from_isbn blocks, so the whole check runs in a worker thread.
    params, redirect = await run_in_threadpool(prepare_search_input, search_input(request))
    if redirect is not None:
        return RedirectResponse(redirect, status_code=status.HTTP_303_SEE_OTHER)

    param = search_param(params)
    page = page_number(param.get("page"))
    sort = param.get("sort")

    # Exposes the Solr query internals to admins debugging a search; off outside local dev.
    solr_internals_params = SolrInternalsParams.model_validate(dict(params)) if get_ol_env().OL_EXPOSE_SOLR_INTERNALS_PARAMS else None

    if param:
        search_response, works, readable_count = await _run_work_search_async(
            param, rows=SEARCH_ROWS, page=page, sort=sort, solr_internals_params=solr_internals_params
        )
    else:
        search_response = SearchResponse(facet_counts=None, sort="", docs=[], num_found=0, solr_select="")
        works, readable_count = [], None

    # Surface an author row above the results when the query names the author of one of the
    # top works. No extra Solr round-trip: it reuses the docs this search already returned.
    q_param = " ".join(search_q_list(params))
    author_suggestions = derive_authors(search_response.docs, q_param)
    # One reading-state lookup for the page, awaited rather than bridged: the sync version
    # waits on async_bridge's loop thread and stalls this worker for the round trip.
    reading_states = await get_reading_states_async(user, works)

    # ShellUser.is_librarian is librarian-or-higher, the same check the dashboard, the
    # Solr editions toggle and the row extras need. Only the admin-only blocks need the
    # full user, and only super-librarians or admins can be admins, so others skip that
    # second lookup.
    is_librarian = bool(user and user.is_librarian)
    full_user = await run_in_threadpool(get_current_user) if user and user.is_super_librarian else None
    is_admin = bool(full_user and full_user.is_admin())

    # Rendering is sync and reads record data (the row's loan state), so it runs in a
    # worker thread rather than on the event loop.
    body = await run_in_threadpool(
        render_work_search_body,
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
            layout=results_layout(request),
            nav=SearchNav.from_query(request.url.path, dict(request.query_params)),
            sort_menu=sort_links.menu(search_response.sort, scheme="works"),
            quality_criteria=get_quality_criteria(path=request.url.path, query=request.url.query) if is_librarian else [],
            is_librarian=is_librarian,
            is_admin=is_admin,
            show_librarian_extras=is_librarian,
            has_solr_editions_enabled=req_context.get().solr_editions,
            debug=bool(params.get("debug")),
            debug_fulltext=bool(params.get("debug_fulltext")),
        ),
    )
    return SitePage(body, page=PageMeta(bodyclass=("search-page",)))
