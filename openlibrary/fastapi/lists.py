from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse
from markupsafe import Markup
from pydantic import BaseModel

from infogami.infobase import client
from openlibrary.accounts import get_current_user
from openlibrary.core.helpers import datestr
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.coverstore.code import render_list_preview_image
from openlibrary.fastapi.auth import AuthenticatedUser, require_authenticated_user
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.plugins.openlibrary import lists as legacy_lists
from openlibrary.plugins.openlibrary.lists import (
    ListEditionsModel,
    ListRecord,
    ListSubjectsModel,
    SpamListError,
    get_list,
    get_list_editions,
    get_list_seeds,
    get_list_subjects,
    save_list_record,
)
from openlibrary.plugins.openlibrary.lists import list_seeds_process_update as _process_seeds_update
from openlibrary.plugins.openlibrary.lists import lists_delete as _LegacyListsDelete
from openlibrary.plugins.openlibrary.lists_landing import landing_context
from openlibrary.plugins.upstream import utils
from openlibrary.plugins.upstream.addbook import encode_url_path
from openlibrary.plugins.upstream.mybooks import MyBooksTemplate, shelf_ids
from openlibrary.plugins.upstream.utils import format_user_text
from openlibrary.utils.dateutil import current_year
from openlibrary.utils.request_context import site, web_ctx_ip

if TYPE_CHECKING:
    from starlette.datastructures import URL

router = APIRouter(tags=["lists"])
pages = APIRouter(route_class=SitePageRoute)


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
        with web_ctx_ip():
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
        with web_ctx_ip():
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
        with web_ctx_ip():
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


@pages.get("/people/{username}/lists")
def people_lists(username: str, request: Request, user: CurrentUserDep) -> SitePage:
    """A patron's lists, inside the My Books layout."""
    if not site.get().get(f"/people/{username}"):
        body = render_jinja_template("account/follows_notfound.html.jinja", path=request.url.path)
        return SitePage(body, page=PageMeta(title=_("Page not found")), status_code=status.HTTP_404_NOT_FOUND)

    mb = MyBooksTemplate(username, "lists")
    current_user_key = mb.me.key if mb.me else None
    lists = [lst.card(current_user_key=current_user_key) for lst in mb.user.get_lists()]
    changes = site.get().recentchanges({"author": mb.user.key, "limit": 5})
    request_path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    pending_action_msg = mb.get_pending_action_banner(request.cookies.get("pending_action") or "") if mb.me else ""
    body = render_jinja_template(
        "lists/lists.html.jinja",
        mb=mb,
        lists=lists,
        changes=changes,
        request_path=request_path,
        shelf_ids=shelf_ids(),
        year=current_year(),
        pending_action_msg=pending_action_msg,
        datestr=datestr,
        header_title=_("Lists (%(count)d)", count=len(mb.lists)),
    )
    return SitePage(
        body,
        page=PageMeta(
            title=_("Lists (%(count)d)", count=len(mb.lists)),
            bodyclass=("user-lists-page",),
        ),
    )


def _list_seed_fields(lst) -> list[dict]:
    """The seeds the edit form renders, as {key, position, notes}."""
    seeds = []
    for seed in getattr(lst, "seeds", None) or []:
        if isinstance(seed, str):
            seeds.append({"key": seed if seed.startswith("/") else f"/subjects/{seed}", "position": None, "notes": None})
        elif "thing" in seed:
            seeds.append({"key": seed["thing"]["key"], "position": seed.get("position"), "notes": seed.get("notes")})
        else:
            seeds.append({"key": seed.get("key", ""), "position": seed.get("position"), "notes": seed.get("notes")})
    return seeds or [{"key": "", "position": None, "notes": None}]


def _render_list_edit(lst, new: bool, user: CurrentUserDep) -> SitePage:
    body = render_jinja_template(
        "type/list/edit.html.jinja",
        lst=lst,
        new=new,
        seeds=_list_seed_fields(lst),
        comment=getattr(lst, "comment_", ""),
    )
    title = _("Editing list: %(list_name)s", list_name=lst.name) if not new else _("Create a list")
    return SitePage(body, page=PageMeta(title=title, cssfile="list-edit", robots="noindex,nofollow"))


def _permission_denied(request: Request, user: CurrentUserDep, message: str) -> SitePage:
    body = render_jinja_template(
        "permission_denied.html.jinja",
        path=request.url.path,
        error=message,
        user=user,
        login_url="/account/login?" + utils.urlencode({"redirect": request.url.path}),
    )
    return SitePage(body, page=PageMeta(title=_("Permission Denied")), status_code=status.HTTP_403_FORBIDDEN)


async def _list_form_data(request: Request) -> dict:
    if (request.headers.get("content-type") or "").startswith("application/json"):
        data = await request.json()
        return data if isinstance(data, dict) else {}
    form = await request.form()
    data = utils.unflatten({key: form[key] for key in form})
    return data if isinstance(data, dict) else {}


def _list_saved_response(request: Request, list_key: str) -> Response:
    if (request.headers.get("content-type") or "").startswith("application/json"):
        return JSONResponse({"key": list_key})
    return RedirectResponse(encode_url_path(list_key), status_code=status.HTTP_303_SEE_OTHER)


def _list_spam_response() -> SitePage:
    body = render_jinja_template("message.html.jinja", title=_("Oops"), message=_("Something went wrong. Please try again later."))
    return SitePage(body, page=PageMeta(title=_("Oops")))


@pages.get("/people/{username}/lists/add")
def lists_add_form(request: Request, username: str, user: CurrentUserDep) -> SitePage:
    user_key = f"/people/{username}"
    if not site.get().can_write(user_key):
        return _permission_denied(request, user, f"Permission denied to edit {user_key}.")
    if request.query_params:
        params: dict[str, str | list[str]] = {}
        for key in request.query_params:
            values = request.query_params.getlist(key)
            params[key] = values if len(values) > 1 else values[0]
        data = utils.unflatten(params)
        record = ListRecord.from_mapping(data if isinstance(data, dict) else {})
    else:
        record = ListRecord.from_mapping({})
    return _render_list_edit(record, new=True, user=user)


@pages.get("/people/{username}/lists/{list_id}/edit")
def lists_edit_form(request: Request, username: str, list_id: str, user: CurrentUserDep) -> SitePage:
    list_key = f"/people/{username}/lists/{list_id}"
    if not site.get().can_write(list_key):
        return _permission_denied(request, user, f"Permission denied to edit {list_key}.")
    if not (lst := site.get().get(list_key)):
        body = render_jinja_template("account/follows_notfound.html.jinja", path=request.url.path)
        return SitePage(body, page=PageMeta(title=_("Page not found")), status_code=status.HTTP_404_NOT_FOUND)
    return _render_list_edit(lst, new=False, user=user)


@pages.post("/people/{username}/lists/add")
async def lists_add(request: Request, username: str, user: CurrentUserDep) -> Response:
    user_key = f"/people/{username}"
    if not await run_in_threadpool(lambda: site.get().can_write(user_key)):
        return _permission_denied(request, user, f"Permission denied to edit {user_key}.")

    data = await _list_form_data(request)
    record = ListRecord.from_mapping(data)
    try:
        list_key = await run_in_threadpool(save_list_record, record, f"{user_key}/lists", None, data.get("_comment"))
    except SpamListError:
        return _list_spam_response()
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="A list name is required.")
    return _list_saved_response(request, list_key)


@pages.post("/people/{username}/lists/{list_id}/edit")
async def lists_edit(request: Request, username: str, list_id: str, user: CurrentUserDep) -> Response:
    list_key = f"/people/{username}/lists/{list_id}"
    if not await run_in_threadpool(lambda: site.get().can_write(list_key)):
        return _permission_denied(request, user, f"Permission denied to edit {list_key}.")

    data = await _list_form_data(request)
    record = ListRecord.from_mapping(data)
    try:
        list_key = await run_in_threadpool(save_list_record, record, list_key, list_id, data.get("_comment"))
    except SpamListError:
        return _list_spam_response()
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="A list name is required.")
    return _list_saved_response(request, list_key)


def _embed_item(seed) -> dict:
    doc = seed.document
    cover = seed.get_cover()
    ebook = doc.get_ebook_info() if seed.type in ("edition", "work") else {}
    if seed.type == "work":
        authors = doc.get_authors()
    elif seed.type == "edition":
        authors = doc.works[0].get_authors() if doc.works else doc.get_authors()
    else:
        authors = []
    return {
        "url": seed.url,
        "title": seed.title,
        "type": seed.type,
        "cover_url": cover.url("M") if cover else "/static/images/icons/avatar_book-sm.png",
        "ebook": ebook,
        "authors": [{"url": a.url(), "name": a.name} for a in authors],
    }


@pages.get("/people/{username}/lists/{list_id}/embed")
def list_embed(request: Request, username: str, list_id: str, page: Annotated[str, Query()] = "1") -> SitePage:
    key = f"/people/{username}/lists/{list_id}"
    if not (lst := site.get().get(key)) or lst.type.key != "/type/list":
        body = render_jinja_template("account/follows_notfound.html.jinja", path=request.url.path)
        return SitePage(body, page=PageMeta(title=_("Page not found")), status_code=status.HTTP_404_NOT_FOUND)

    page_size = 10
    page_number = int(page) if page.isdigit() and int(page) > 0 else 1
    seeds = lst.get_seeds(sort=True)
    page_seeds = seeds[(page_number - 1) * page_size : page_number * page_size]
    body = render_jinja_template(
        "type/list/embed.html.jinja",
        list=lst,
        owner=lst.get_owner(),
        items=[_embed_item(seed) for seed in page_seeds],
        page=page_number,
        total_pages=max(1, (len(seeds) + page_size - 1) // page_size),
        description_html=Markup(format_user_text(lst.description)) if lst.description else "",
    )
    return SitePage(body, page=PageMeta(title=lst.name, cssfile="form", show_ol_shell=False))


@router.get("/people/{username}/lists/{list_id}/feeds/updates.atom")
def list_feed_updates(request: Request, username: str, list_id: str) -> Response:
    key = f"/people/{username}/lists/{list_id}"
    if not (lst := site.get().get(key)):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    editions = lst.get_editions()
    lst.load_changesets(editions)
    entries = []
    for edition in editions:
        change = edition.recent_changeset
        entries.append(
            {
                "title": edition.title,
                "url": edition.url(),
                "key": edition.key,
                "updated": change.timestamp,
                "summary": change.comment,
                "author": {"name": change.author.displayname, "key": change.author.key} if change.author else None,
            }
        )
    last_update = lst.last_update or lst.last_modified
    body = render_jinja_template(
        "lists/feed_updates.xml.jinja",
        list=lst,
        entries=entries,
        home=str(request.base_url).rstrip("/"),
        updated=last_update,
    )
    return Response(body, media_type='application/atom+xml; charset="utf-8"')


@router.get("/people/{username}/lists/{list_id}/preview.png")
def list_preview(username: str, list_id: str) -> Response:
    image_bytes = render_list_preview_image(f"/people/{username}/lists/{list_id}")
    return Response(image_bytes, media_type="image/png")
