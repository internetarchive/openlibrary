from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from markupsafe import Markup
from pydantic import BaseModel

from infogami.infobase import client
from openlibrary.accounts import get_current_user
from openlibrary.core import formats
from openlibrary.core.helpers import texsafe, urlsafe
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.auth import AuthenticatedUser, require_authenticated_user
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.plugins.openlibrary import lists as legacy_lists
from openlibrary.plugins.openlibrary.lists import (
    ListEditionsModel,
    ListSubjectsModel,
    SpamListError,
    get_list,
    get_list_editions,
    get_list_exports,
    get_list_seeds,
    get_list_subjects,
)
from openlibrary.plugins.openlibrary.lists import list_seeds_process_update as _process_seeds_update
from openlibrary.plugins.openlibrary.lists import lists_delete as _LegacyListsDelete
from openlibrary.plugins.openlibrary.lists_landing import landing_context
from openlibrary.utils.request_context import site

if TYPE_CHECKING:
    from starlette.datastructures import URL

router = APIRouter(tags=["lists"])
pages = APIRouter(route_class=SitePageRoute)


class ListExportQuery(BaseModel):
    format: str = "html"


class ExportRoute(SitePageRoute):
    """Export routes, which serve the JSON and YAML formats too: only the formats a browser or crawler reads are checked for a human."""

    def needs_human_check(self, request: Request) -> bool:
        return request.query_params.get("format", "html") in ("html", "bibtex")


exports = APIRouter(route_class=ExportRoute)


def _http_error_from_infobase(e: client.ClientException, detail: str | None = None) -> HTTPException:
    """Turn an Infobase ClientException into an HTTPException with the same status.

    The detail (Infobase's JSON error by default) is returned only for 4xx errors, e.g.
    a 409 edit conflict. For 5xx, in-process Infobase puts the raw text of an internal
    exception in the message, so the client gets a generic one instead.
    """
    status_code = int(e.status.split()[0])
    if status_code >= 500:
        return HTTPException(status_code=status_code, detail="Internal error.")
    # Remote Infobase passes the response body through as bytes.
    error_json = e.json.decode("utf-8") if isinstance(e.json, bytes) else e.json
    return HTTPException(status_code=status_code, detail=detail or error_json or str(e))


class ListsJsonLinks(BaseModel):
    """Pagination links for a lists.json response."""

    self: str
    next: str | None = None
    prev: str | None = None


class ListPreviewEntry(BaseModel):
    """A single list entry in a lists.json response."""

    url: str
    full_url: str
    name: str
    seed_count: int
    last_update: str | None = None


class ListsJsonResponse(BaseModel):
    """Response model for GET /<entity>/lists.json endpoints."""

    links: ListsJsonLinks
    size: int
    entries: list[ListPreviewEntry]


class CreateListBody(BaseModel):
    """Request body for creating a new list."""

    name: str = ""
    description: str = ""
    tags: list[str] = []
    seeds: list[dict[str, Any] | str] = []


class CreateListResponse(BaseModel):
    """Response model for POST /people/{username}/lists.json.

    Uses `extra="allow"` to preserve any additional fields returned
    by the underlying `site.save()` call (e.g. ``type``, ``created``,
    ``last_modified``) for backward compatibility.
    """

    key: str
    revision: int

    model_config = {"extra": "allow"}


def _get_list_or_404(key: str, raw: bool) -> dict:
    """Fetch a list by key and raise 404 if not found or deleted."""
    if not (lst := get_list(key, raw=raw)) or lst.get("type", {}).get("key") == "/type/delete":
        raise HTTPException(status_code=404, detail="List or Series not found")
    return lst


def _process_list_delete(key: str) -> dict:
    """Shared delete logic for both route variants."""

    user = get_current_user()

    if user and not user.is_admin() and (user.key and not key.startswith(user.key)):
        raise HTTPException(status_code=403, detail="Permission denied.")

    doc = site.get().get(key)
    if doc is None or doc.type.key != "/type/list":
        raise HTTPException(status_code=404, detail="Not found.")

    try:
        _LegacyListsDelete.process_delete(doc, key)
    except client.ClientException as e:
        raise _http_error_from_infobase(e)

    return {"status": "ok"}


UsernamePath = Annotated[str, Path(description="The patron's username")]
RawFlag = Annotated[bool, Query(alias="_raw", description="Return raw database record")]
ListOLID = Annotated[str, Path(description="The OLID, e.g. OL123L", pattern=r"OL\d+L")]


@router.get("/people/{username}/lists/{list_id}.json")
def list_view_json_user_lists(
    username: UsernamePath,
    list_id: ListOLID,
    raw: RawFlag = False,
) -> dict:
    """
    Returns JSON metadata for a user-owned list.

    Example:
    /people/mekBot/lists/OL123L.json
    """
    key = f"/people/{username}/lists/{list_id}"
    return _get_list_or_404(key, raw=raw)


@router.get("/lists/{list_id}.json")
@router.get("/series/{list_id}.json")
def list_view_json_public(
    request: Request,
    list_id: ListOLID,
    raw: RawFlag = False,
) -> dict:
    """
    Returns JSON metadata for a public list or series.

    Examples:
    /lists/OL456L.json
    /series/OL789L.json
    """
    category = request.url.path.split("/")[1]
    key = f"/{category}/{list_id}"
    return _get_list_or_404(key, raw=raw)


@router.post("/people/{username}/lists/{list_id}/delete.json")
def lists_delete(
    username: UsernamePath,
    list_id: ListOLID,
    _: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
) -> dict:
    """Delete a list owned by the given user."""
    return _process_list_delete(f"/people/{username}/lists/{list_id}")


@router.post("/lists/{list_id}/delete.json")
def lists_delete_no_prefix(
    list_id: ListOLID,
    _: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
) -> dict:
    """Delete a list (legacy path without username prefix)."""
    return _process_list_delete(f"/lists/{list_id}")


class ListsJsonPagination:
    """Request + pagination dependency for lists.json endpoints."""

    def __init__(
        self,
        request: Request,
        offset: Annotated[int, Query(ge=0, description="Pagination offset")] = 0,
        limit: Annotated[int, Query(ge=0, le=100, description="Number of items to return (max 100)")] = 50,
    ):
        self.request: Request = request
        self.offset: int = offset
        self.limit: int = limit


CommonListsJsonPagination = Annotated[ListsJsonPagination, Depends()]


def _lists_json_data(
    seed_path: str,
    pagination: ListsJsonPagination,
) -> ListsJsonResponse:
    """Shared helper for lists.json endpoints."""
    data = legacy_lists.lists_json.get_lists_data(
        seed_path,
        limit=pagination.limit,
        offset=pagination.offset,
        query_path=pagination.request.url.path,
    )
    if data is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return ListsJsonResponse(**data)


@router.get("/people/{username}/lists.json", response_model=ListsJsonResponse, response_model_exclude_none=True)
def lists_json_people(username: str, pagination: CommonListsJsonPagination) -> ListsJsonResponse:
    return _lists_json_data(f"/people/{username}", pagination)


@router.get("/books/OL{edition_id}M/lists.json", response_model=ListsJsonResponse, response_model_exclude_none=True)
def lists_json_books(edition_id: int, pagination: CommonListsJsonPagination) -> ListsJsonResponse:
    return _lists_json_data(f"/books/OL{edition_id}M", pagination)


@router.get("/works/OL{work_id}W/lists.json", response_model=ListsJsonResponse, response_model_exclude_none=True)
def lists_json_works(work_id: int, pagination: CommonListsJsonPagination) -> ListsJsonResponse:
    return _lists_json_data(f"/works/OL{work_id}W", pagination)


@router.get("/authors/OL{author_id}A/lists.json", response_model=ListsJsonResponse, response_model_exclude_none=True)
def lists_json_authors(author_id: int, pagination: CommonListsJsonPagination) -> ListsJsonResponse:
    return _lists_json_data(f"/authors/OL{author_id}A", pagination)


@router.get("/subjects/{subject_key:path}/lists.json", response_model=ListsJsonResponse, response_model_exclude_none=True)
def lists_json_subjects(subject_key: str, pagination: CommonListsJsonPagination) -> ListsJsonResponse:
    return _lists_json_data(f"/subjects/{subject_key}", pagination)


@router.post("/people/{username}/lists.json", response_model=CreateListResponse)
def lists_json_post(
    username: str,
    body: CreateListBody,
    _: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
) -> dict[str, Any]:
    current_site = site.get()
    user_key = f"/people/{username}"
    user = current_site.get(user_key)

    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    if not current_site.can_write(user_key):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Permission denied.",
        )

    try:
        result = legacy_lists.lists_json.process_new_list(user, body.model_dump(), current_site)
    except SpamListError:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Permission denied.",
        )
    # SpamListError is a ValueError, so this must stay below it.
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except client.ClientException as e:
        raise _http_error_from_infobase(e, str(e))

    return result


def _get_list_seeds_or_404(key: str) -> dict:
    lst = get_list_seeds(key)
    if lst is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="List or Series not found")
    return lst


def _update_list_seeds(key: str, payload: dict) -> dict:
    s = site.get()
    lst = s.get(key)

    if lst is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="List or Series not found")

    if not s.can_write(key):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied.")

    try:
        # Pass the payload safely directly to the legacy processor
        data = {"add": payload.get("add", []), "remove": payload.get("remove", [])}
        return _process_seeds_update(lst, data, key)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except client.ClientException as e:
        raise _http_error_from_infobase(e)


@router.get("/people/{username}/lists/{olid}/seeds.json")
def list_seeds_json_user(username: UsernamePath, olid: ListOLID) -> dict:
    return _get_list_seeds_or_404(f"/people/{username}/lists/{olid}")


@router.get("/people/{username}/series/{olid}/seeds.json")
def series_seeds_json_user(username: UsernamePath, olid: ListOLID) -> dict:
    return _get_list_seeds_or_404(f"/people/{username}/series/{olid}")


@router.get("/lists/{olid}/seeds.json")
def list_seeds_json_public(olid: ListOLID) -> dict:
    return _get_list_seeds_or_404(f"/lists/{olid}")


@router.get("/series/{olid}/seeds.json")
def series_seeds_json_public(olid: ListOLID) -> dict:
    return _get_list_seeds_or_404(f"/series/{olid}")


@router.post("/people/{username}/lists/{olid}/seeds.json")
def update_list_seeds_json_user(
    username: UsernamePath, olid: ListOLID, payload: Annotated[dict, Body(...)], _: Annotated[AuthenticatedUser, Depends(require_authenticated_user)]
) -> dict:
    return _update_list_seeds(f"/people/{username}/lists/{olid}", payload)


@router.post("/people/{username}/series/{olid}/seeds.json")
def update_series_seeds_json_user(
    username: UsernamePath, olid: ListOLID, payload: Annotated[dict, Body(...)], _: Annotated[AuthenticatedUser, Depends(require_authenticated_user)]
) -> dict:
    return _update_list_seeds(f"/people/{username}/series/{olid}", payload)


@router.post("/lists/{olid}/seeds.json")
def update_list_seeds_json_public(
    olid: ListOLID, payload: Annotated[dict, Body(...)], _: Annotated[AuthenticatedUser, Depends(require_authenticated_user)]
) -> dict:
    return _update_list_seeds(f"/lists/{olid}", payload)


@router.post("/series/{olid}/seeds.json")
def update_series_seeds_json_public(
    olid: ListOLID, payload: Annotated[dict, Body(...)], _: Annotated[AuthenticatedUser, Depends(require_authenticated_user)]
) -> dict:
    return _update_list_seeds(f"/series/{olid}", payload)


class GetListEditionsParams:
    def __init__(
        self,
        request: Request,
        limit: Annotated[int, Query(ge=0, description="Number of items to return")] = 50,
        offset: Annotated[int, Query(ge=0, description="Pagination offset")] = 0,
    ):
        self.url: URL = request.url
        self.limit: int = limit
        self.offset: int = offset


def _get_editions_response(key: str, params: GetListEditionsParams) -> ListEditionsModel:
    if response_data := get_list_editions(key=key, url=params.url, offset=params.offset, limit=params.limit):
        return response_data

    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Editions not found")


CommonPagination = Annotated[GetListEditionsParams, Depends()]


@router.get("/lists/{olid}/editions.json", response_model=ListEditionsModel)
def list_editions_json(olid: ListOLID, params: CommonPagination) -> ListEditionsModel:
    """
    Get paginated editions for a public list.
    """
    key = f"/lists/{olid}"
    return _get_editions_response(key, params)


@router.get("/people/{username}/lists/{olid}/editions.json", response_model=ListEditionsModel)
def list_editions_json_people(username: UsernamePath, olid: ListOLID, params: CommonPagination) -> ListEditionsModel:
    """
    Get paginated editions for a specific user's list.
    """
    key = f"/people/{username}/lists/{olid}"
    return _get_editions_response(key, params)


@router.get("/series/{olid}/editions.json", response_model=ListEditionsModel)
def series_editions_json(olid: ListOLID, params: CommonPagination) -> ListEditionsModel:
    """
    Get paginated editions for a specific series.
    """
    key = f"/series/{olid}"
    return _get_editions_response(key, params)


CommonSubjectsLimit = Annotated[int, Query(ge=0, description="Number of subjects to return")]


@router.get("/people/{username}/lists/{olid}/subjects.json", response_model=ListSubjectsModel)
def list_subjects_json_user(username: UsernamePath, olid: ListOLID, limit: CommonSubjectsLimit = 20) -> ListSubjectsModel:
    key = f"/people/{username}/lists/{olid}"
    if data := get_list_subjects(key, limit):
        return data
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="List or Series not found")


@router.get("/lists/{olid}/subjects.json", response_model=ListSubjectsModel)
def list_subjects_json_public(olid: ListOLID, limit: CommonSubjectsLimit = 20) -> ListSubjectsModel:
    key = f"/lists/{olid}"
    if data := get_list_subjects(key, limit):
        return data
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="List or Series not found")


@router.get("/series/{olid}/subjects.json", response_model=ListSubjectsModel)
def list_subjects_json_series(olid: ListOLID, limit: CommonSubjectsLimit = 20) -> ListSubjectsModel:
    key = f"/series/{olid}"
    if data := get_list_subjects(key, limit):
        return data
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="List or Series not found")


@pages.get("/lists")
def lists_home(user: CurrentUserDep) -> SitePage:
    # The shell's user carries no lists, so the "Your lists" section reads the member's own document.
    owner = site.get().get(user.key) if user else None
    body = render_jinja_template("lists/home.html.jinja", **landing_context(owner))
    return SitePage(body, page=PageMeta(title=_("Lists"), cssfile="lists-home", bodyclass=("full-width",)))


def _book_export_authors(book) -> list:
    works = book.get("works")
    return (works[0].get_authors() if works else book.get_authors()) or []


def _export_not_found(request: Request) -> SitePage:
    return SitePage(
        render_jinja_template("lists/export_notfound.html.jinja", path=request.url.path),
        page=PageMeta(title=_("%(path)s is not found", path=request.url.path)),
        status_code=status.HTTP_404_NOT_FOUND,
    )


def _list_export(request: Request, key: str, query: ListExportQuery, title: str = "") -> Response:
    """Serve a list's HTML, BibTeX, JSON or YAML export, at its readable URL."""
    lst = site.get().get(key)
    if not lst:
        return _export_not_found(request)

    if title != (slug := urlsafe(lst.name or "unnamed")):
        url = request.url.replace(path=f"{key}/{slug}/export")
        return RedirectResponse(f"{url.path}?{url.query}" if url.query else url.path, status_code=status.HTTP_301_MOVED_PERMANENTLY)

    export_format = query.format
    if export_format == "json":
        return JSONResponse(get_list_exports(lst, raw=True))
    if export_format == "yaml":
        return Response(formats.dump_yaml(get_list_exports(lst, raw=True)), media_type="application/yaml")
    if export_format not in ("html", "bibtex"):
        return _export_not_found(request)

    data = get_list_exports(lst)
    authors_by_book = {book.key: _book_export_authors(book) for book in data["editions"] + data["works"]}

    if export_format == "bibtex":
        bibtex_authors = {key: Markup(" and ".join(texsafe(a.get("name") or "unnamed") for a in authors)) for key, authors in authors_by_book.items()}
        body = render_jinja_template(
            "lists/export_as_bibtex.html.jinja",
            editions=data["editions"],
            works=data["works"],
            authors=data["authors"],
            bibtex_authors=bibtex_authors,
            texsafe=lambda value: Markup(texsafe(str(value))),
        )
        return Response(body, media_type="text/html; charset=utf-8")

    body = render_jinja_template(
        "lists/export_as_html.html.jinja",
        list=lst,
        editions=data["editions"],
        works=data["works"],
        authors=data["authors"],
        authors_by_book=authors_by_book,
        home=str(request.base_url).rstrip("/"),
    )
    return HTMLResponse(body)


@exports.get("/people/{username}/lists/{list_id}/export")
def people_list_export(request: Request, username: UsernamePath, list_id: ListOLID, query: Annotated[ListExportQuery, Query()]) -> Response:
    return _list_export(request, f"/people/{username}/lists/{list_id}", query)


@exports.get("/people/{username}/lists/{list_id}/{title}/export")
def people_list_export_with_title(
    request: Request, username: UsernamePath, list_id: ListOLID, title: str, query: Annotated[ListExportQuery, Query()]
) -> Response:
    return _list_export(request, f"/people/{username}/lists/{list_id}", query, title)


@exports.get("/people/{username}/series/{list_id}/export")
def people_series_export(request: Request, username: UsernamePath, list_id: ListOLID, query: Annotated[ListExportQuery, Query()]) -> Response:
    return _list_export(request, f"/people/{username}/series/{list_id}", query)


@exports.get("/people/{username}/series/{list_id}/{title}/export")
def people_series_export_with_title(
    request: Request, username: UsernamePath, list_id: ListOLID, title: str, query: Annotated[ListExportQuery, Query()]
) -> Response:
    return _list_export(request, f"/people/{username}/series/{list_id}", query, title)


@exports.get("/lists/{list_id}/export")
def list_export(request: Request, list_id: ListOLID, query: Annotated[ListExportQuery, Query()]) -> Response:
    return _list_export(request, f"/lists/{list_id}", query)


@exports.get("/lists/{list_id}/{title}/export")
def list_export_with_title(request: Request, list_id: ListOLID, title: str, query: Annotated[ListExportQuery, Query()]) -> Response:
    return _list_export(request, f"/lists/{list_id}", query, title)


@exports.get("/series/{list_id}/export")
def series_export(request: Request, list_id: ListOLID, query: Annotated[ListExportQuery, Query()]) -> Response:
    return _list_export(request, f"/series/{list_id}", query)


@exports.get("/series/{list_id}/{title}/export")
def series_export_with_title(request: Request, list_id: ListOLID, title: str, query: Annotated[ListExportQuery, Query()]) -> Response:
    return _list_export(request, f"/series/{list_id}", query, title)
