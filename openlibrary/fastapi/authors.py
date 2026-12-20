"""The authors pages."""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from markupsafe import Markup

from infogami.core.db import ValidationException
from infogami.infobase.client import ClientException
from openlibrary import accounts
from openlibrary.core import formats
from openlibrary.core.helpers import datestr, uniq
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.dependencies import ClientIpDep  # noqa: TC001
from openlibrary.fastapi.shared.site_page import SitePage, SitePageRoute
from openlibrary.fastapi.shared.utils import set_flash_cookie
from openlibrary.i18n import gettext as _
from openlibrary.plugins.openlibrary.librarian_dashboard import get_quality_criteria
from openlibrary.plugins.upstream import utils
from openlibrary.plugins.upstream.addbook import encode_url_path, trim_doc, validate_links
from openlibrary.plugins.upstream.covers import IMAGE_KINDS, image_validator, upload_to_coverstore
from openlibrary.plugins.upstream.mybooks import get_reading_states, shelf_button_for
from openlibrary.plugins.upstream.utils import (
    format_author_identifier_value,
    format_user_text,
    get_coverstore_public_url,
    get_identifier_config,
    is_http_url,
    item_image,
    vue_component_html,
)
from openlibrary.plugins.worksearch.code import random_author_search_async
from openlibrary.plugins.worksearch.results import build_search_result_row
from openlibrary.plugins.worksearch.sort_menu import SortMenu
from openlibrary.utils.request_context import req_context, site, web_ctx_ip

pages = APIRouter(route_class=SitePageRoute)
router = APIRouter()


@pages.get("/authors")
async def authors(q: str = "") -> SitePage:
    body = render_jinja_template("authors/index.html.jinja", results=await random_author_search_async(), q=q)
    return SitePage(body, page=PageMeta(title=_("Authors")))


def _author_redirect(page, request: Request) -> RedirectResponse | None:
    canonical = page.url()
    if request.url.path != canonical:
        url = request.url.replace(path=canonical)
        return RedirectResponse(f"{url.path}?{url.query}" if url.query else url.path, status_code=status.HTTP_301_MOVED_PERMANENTLY)
    return None


def _author_or_404(author_id: str) -> Any:
    if not (page := site.get().get(f"/authors/OL{author_id}A")):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return page


def _author_view(request: Request, author_id: str, name: str = "") -> Response:
    page = _author_or_404(author_id)
    if redirect := _author_redirect(page, request):
        return redirect

    mode = request.query_params.get("m")
    if mode == "edit":
        return RedirectResponse(page.url() + "/edit", status_code=status.HTTP_303_SEE_OTHER)
    if mode == "history":
        return _author_history(page, request)
    if mode == "diff":
        return _author_diff(page, request)
    if mode not in (None, "view"):
        return RedirectResponse(page.url(), status_code=status.HTTP_303_SEE_OTHER)

    q = request.query_params.get("q", "")
    sort = request.query_params.get("sort", "editions")
    page_param = request.query_params.get("page", "1")
    page_number = int(page_param) if page_param.isdigit() and int(page_param) > 0 else 1
    mode = request.query_params.get("mode", "")
    books = page.get_books(q=q, sort=sort, page=page_number, rows=20, mode=mode)
    books_count = books.num_found or 0
    reader = accounts.get_current_user()
    is_librarian = bool(reader and reader.is_librarian_or_higher())
    show_librarian_extras = bool(reader and (reader.is_admin() or reader.is_librarian()))

    layout = request.query_params.get("layout") or request.cookies.get("LBL") or "details"
    sort_menu = SortMenu.build(
        books.sort,
        path=request.url.path,
        params=dict(request.query_params),
        exclude=["relevance"],
        default_sort="editions",
        can_see_beta_sorts=is_librarian,
        is_bot=req_context.get().is_bot,
    )
    reading_states = get_reading_states(reader, books.docs)
    widget = {
        "shelf_button": Markup(shelf_button_for(page, user_key=reader.key if reader else "") or ""),
        "seed_keys_json": json.dumps([page.key]),
        "current_user_key": reader.key if reader else None,
    }
    rows = [
        build_search_result_row(
            doc,
            user=reader,
            show_librarian_extras=show_librarian_extras,
            include_dropper=True,
            reading_states=reading_states,
            layout=layout,
            seq_index=index,
        )
        for index, doc in enumerate(books.docs)
    ]

    ebooks_only = mode == "ebooks"
    readable_count = books_count if ebooks_only else (page.get_readable_book_count(q=q) if books_count > 0 else 0)

    title = page.get("name") or _("name missing")
    fetch_wikidata = is_librarian
    wikidata = page.wikidata(fetch_missing=fetch_wikidata) if hasattr(page, "wikidata") else None
    locale = req_context.get().lang or "en"
    social_profiles = wikidata.get_external_profiles(locale) if wikidata else []
    infobox = {
        "name": title,
        "key": page.key,
        "photo_thumb": item_image(page.get_photo_url("M"), None) if hasattr(page, "get_photo_url") else None,
        "photo_large": item_image(page.get_photo_url("L"), None) if hasattr(page, "get_photo_url") else None,
        "photo_aspect_ratio": (
            f"aspect-ratio: {page.get_photo_aspect_ratio()}" if hasattr(page, "get_photo_aspect_ratio") and page.get_photo_aspect_ratio() else ""
        ),
        "description": wikidata.get_description(locale) if wikidata else "",
        "bio": Markup(format_user_text(page.get("bio"))),
        "birth_date": page.get("birth_date"),
        "death_date": page.get("death_date"),
        "date": page.get("date"),
        "social_profiles": social_profiles,
        "can_manage": bool(reader),
        "cover_config": json.dumps({"key": "/type/author", "url": get_coverstore_public_url(), "selector": ".bookCover img"}),
    }

    subjects = []
    for label, prefix, facet in (
        (_("Subjects"), "", "subject_facet"),
        (_("Places"), "place:", "place_facet"),
        (_("People"), "person:", "person_facet"),
        (_("Time"), "time:", "time_facet"),
    ):
        items = [(subject, count) for _key, subject, count in (books.facet_counts.get(facet) or [])]
        subjects.append((label, prefix, items))

    remote_ids = []
    if page.get("remote_ids"):
        for ident in get_identifier_config("author")["identifiers"]:
            if ident.name in page.remote_ids:
                remote_ids.append(
                    {
                        "label": ident.label,
                        "href": ident.url.replace("@@@", page.remote_ids[ident.name]),
                        "value": format_author_identifier_value(ident.name, page.remote_ids[ident.name]),
                        "inventaire": ident.name == "wikidata" and "inventaire" not in page.remote_ids,
                    }
                )

    last_change = page.get_most_recent_change()
    author_link = Markup(last_change.author.render_link()) if last_change and last_change.author else None
    databar = {
        "author_link": author_link,
        "date": datestr(page.last_modified) if page.last_modified else "",
        "history_url": f"{page.key}?m=history",
        "edit_url": f"{page.key}?m=edit",
        "show_edit": not page.is_fake_record(),
    }
    try:
        wp_citation = page.wp_citation_fields
    except Exception:  # noqa: BLE001 - wp_citation_fields assumes the page has works
        wp_citation = None

    body = render_jinja_template(
        "type/author/view.html.jinja",
        page=page,
        title=title,
        olid=page.key.split("/")[-1],
        books=books,
        books_count=books_count,
        total_books=books_count,
        criteria=get_quality_criteria(),
        rows=rows,
        layout=layout,
        sort_menu=sort_menu,
        reading_states=reading_states,
        show_librarian_extras=show_librarian_extras,
        is_librarian=is_librarian,
        infobox=infobox,
        subjects=subjects,
        readable_count=readable_count,
        ebooks_only=ebooks_only,
        remote_ids=remote_ids,
        external_links=[{"url": link.get("url"), "title": link.get("title")} for link in page.get("links", []) if is_http_url(link.get("url"))],
        alternate_names=page.get("alternate_names") or [],
        databar=databar,
        wp_citation=wp_citation,
        widget=widget,
        request=request,
    )
    description = _("Author of %(book_titles)s", book_titles=", ".join(work.title for work in books.docs[:8])) if books.docs else ""
    return SitePage(
        body,
        page=PageMeta(
            title=title,
            description=description,
            metatags=(
                Markup('<meta property="og:title" content="{}">').format(title),
                Markup('<meta property="og:type" content="books.author">'),
                Markup('<meta property="og:image" content="{}">').format(infobox["photo_large"] or ""),
                Markup('<meta property="og:url" content="{}">').format(request.url),
                Markup('<meta property="og:site_name" content="Open Library">'),
                Markup('<meta property="og:description" content="{}">').format(description),
            ),
        ),
    )


def _author_data(request: Request, author_id: str, suffix: str) -> Response:
    page = _author_or_404(author_id)
    canonical = page.url() + suffix
    if request.url.path != canonical:
        url = request.url.replace(path=canonical)
        return RedirectResponse(f"{url.path}?{url.query}" if url.query else url.path, status_code=status.HTTP_301_MOVED_PERMANENTLY)
    data = page.dict() if hasattr(page, "dict") else dict(page)
    if suffix == ".json":
        return JSONResponse(data)
    return Response(formats.dump(data, "yml"), media_type="text/yaml")


@pages.get("/authors/OL{author_id}A")
def author_page(request: Request, author_id: str) -> Response:
    return _author_view(request, author_id)


@pages.get("/authors/OL{author_id}A/{name}")
def author_page_named(request: Request, author_id: str, name: str) -> Response:
    return _author_view(request, author_id, name)


@router.get("/authors/OL{author_id}A.json")
def author_json(request: Request, author_id: str) -> Response:
    return _author_data(request, author_id, ".json")


@router.get("/authors/OL{author_id}A/{name}.json")
def author_json_named(request: Request, author_id: str, name: str) -> Response:
    return _author_data(request, author_id, ".json")


@router.get("/authors/OL{author_id}A.yml")
def author_yml(request: Request, author_id: str) -> Response:
    return _author_data(request, author_id, ".yml")


@router.get("/authors/OL{author_id}A/{name}.yml")
def author_yml_named(request: Request, author_id: str, name: str) -> Response:
    return _author_data(request, author_id, ".yml")


def _author_history(page, request: Request) -> Response:
    page_param = request.query_params.get("page", "1")
    page_number = int(page_param) if page_param.isdigit() and int(page_param) > 0 else 1
    limit = 20
    history = site.get().versions({"key": page.key, "limit": limit, "offset": (page_number - 1) * limit})
    total_pages = max(1, (page.revision + limit - 1) // limit)
    name = page.get("name") or _("Author name unknown")
    body = render_jinja_template(
        "history.html.jinja",
        page=page,
        name=name,
        history=history,
        page_number=page_number,
        total_pages=total_pages,
        datestr=datestr,
    )
    return SitePage(body, page=PageMeta(title=name, robots="noindex,nofollow"))


def _author_diff(page, request: Request) -> Response:
    def as_int(value: str | None) -> int | None:
        return int(value) if value and value.isdigit() else None

    b_revision = as_int(request.query_params.get("b")) or page.revision
    a_revision = as_int(request.query_params.get("a"))
    if a_revision is None:
        a_revision = max(1, b_revision - 1)

    b = site.get().get(page.key, b_revision)
    if not b:
        return RedirectResponse(page.url(), status_code=status.HTTP_303_SEE_OTHER)
    a = site.get().get(page.key, a_revision) if a_revision > 0 else None
    a_data = a.dict() if a else {}
    b_data = b.dict()

    ignored = {"key", "type", "revision", "latest_revision", "created", "last_modified", "comment_"}
    diffs = []
    for field in sorted((set(a_data) | set(b_data)) - ignored):
        left, right = a_data.get(field), b_data.get(field)
        if left == right:
            continue
        kind = "add" if left in (None, "", [], {}) else "rem" if right in (None, "", [], {}) else "mod"
        left_text = json.dumps(left, default=str) if isinstance(left, (dict, list)) else left
        right_text = json.dumps(right, default=str) if isinstance(right, (dict, list)) else right
        diffs.append((field, left_text, right_text, kind))

    title = page.get("name") or page.key
    body = render_jinja_template(
        "diff.html.jinja",
        page=page,
        title=title,
        a=a,
        b=b,
        a_revision=a_revision,
        b_revision=b_revision,
        diffs=diffs,
    )
    return SitePage(body, page=PageMeta(title=_("Diff on %s", page.key), robots="noindex,nofollow"))


def _author_edit_infobox(page, reader) -> dict:
    wikidata = page.wikidata(bust_cache=True, fetch_missing=True) if hasattr(page, "wikidata") else None
    locale = req_context.get().lang or "en"
    return {
        "name": page.get("name") or "",
        "key": page.key,
        "photo_thumb": item_image(page.get_photo_url("M"), None) if hasattr(page, "get_photo_url") else None,
        "photo_large": item_image(page.get_photo_url("L"), None) if hasattr(page, "get_photo_url") else None,
        "photo_aspect_ratio": (
            f"aspect-ratio: {page.get_photo_aspect_ratio()}" if hasattr(page, "get_photo_aspect_ratio") and page.get_photo_aspect_ratio() else ""
        ),
        "description": wikidata.get_description(locale) if wikidata else "",
        "bio": Markup(format_user_text(page.get("bio"))),
        "birth_date": page.get("birth_date"),
        "death_date": page.get("death_date"),
        "date": page.get("date"),
        "social_profiles": wikidata.get_external_profiles(locale) if wikidata else [],
        "can_manage": bool(reader),
        "cover_config": json.dumps({"key": "/type/author", "url": get_coverstore_public_url(), "selector": ".bookCover img"}),
    }


def _render_author_edit(page, request: Request) -> Response:
    reader = accounts.get_current_user()
    is_super_librarian = bool(reader and reader.is_super_librarian_or_higher())
    identifiers_html = Markup(
        vue_component_html(
            "IdentifiersInput",
            attrs={
                "assigned-ids-string": dict(page.remote_ids),
                "output-selector": "#hiddenAuthorIdentifiers",
                "admin": str(is_super_librarian),
                "input-prefix": "author--remote_ids",
                "id-config-string": [dict(i) for i in get_identifier_config("author")["identifiers"]],
            },
        )
    )
    body = render_jinja_template(
        "type/author/edit.html.jinja",
        page=page,
        title=page.get("name") or _("Edit Author"),
        links=[{"title": link.get("title"), "url": link.get("url")} for link in page.get("links", [])],
        identifiers_html=identifiers_html,
        infobox=_author_edit_infobox(page, reader),
        comment=page.get("comment_", ""),
        is_super_librarian=is_super_librarian,
        is_logged_in=bool(reader),
        login_url="/account/login?" + utils.urlencode({"redirect": request.url.path}),
    )
    return SitePage(body, page=PageMeta(title=page.get("name") or _("Edit Author"), cssfile="author", robots="noindex,nofollow"))


def _author_edit_or_404(author_id: str) -> Any:
    return _author_or_404(author_id)


def _author_edit_redirect(page, request: Request) -> RedirectResponse | None:
    canonical = page.url() + "/edit"
    if request.url.path != canonical:
        url = request.url.replace(path=canonical)
        return RedirectResponse(f"{url.path}?{url.query}" if url.query else url.path, status_code=status.HTTP_301_MOVED_PERMANENTLY)
    return None


def _author_edit_GET(request: Request, author_id: str, name: str = "") -> Response:
    key = f"/authors/OL{author_id}A"
    if not site.get().can_write(key):
        body = render_jinja_template(
            "permission_denied.html.jinja",
            path=request.url.path,
            error=f"Permission denied to edit {key}.",
            user=accounts.get_current_user(),
            login_url="/account/login?" + utils.urlencode({"redirect": request.url.path}),
        )
        return SitePage(body, page=PageMeta(title=_("Permission Denied")), status_code=status.HTTP_403_FORBIDDEN)
    page = _author_edit_or_404(author_id)
    if redirect := _author_edit_redirect(page, request):
        return redirect
    return _render_author_edit(page, request)


async def _author_edit_POST(request: Request, author_id: str, name: str = "") -> Response:
    if not accounts.get_current_user():
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    page = _author_edit_or_404(author_id)
    if redirect := _author_edit_redirect(page, request):
        return redirect

    form = await request.form()
    data = utils.unflatten({key: form[key] for key in form})
    if not isinstance(data, dict):
        data = {}
    comment = data.get("_comment")
    if "_save" in data:
        author_data = data.get("author")
        if not author_data:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST)
        author_data = trim_doc(author_data)
        alternate_names = author_data.get("alternate_names") or ""
        author_data.alternate_names = uniq([author_data.name] + [name.strip() for name in alternate_names.split("\n") if name.strip()])[1:]
        author_data.links = author_data.get("links") or []
        try:
            validate_links(author_data.links)
            page.update(author_data)
            page._save(comment=comment)
            return RedirectResponse(encode_url_path(page.key), status_code=status.HTTP_303_SEE_OTHER)
        except (ClientException, ValidationException) as e:
            page["comment_"] = comment
            response = _render_author_edit(page, request)
            set_flash_cookie(response, "error", str(e))
            return response
    if "_delete" in data:
        page = site.get().new(page.key, {"key": page.key, "type": {"key": "/type/delete"}})
        page._save(comment=comment)
        return RedirectResponse(encode_url_path(page.key), status_code=status.HTTP_303_SEE_OTHER)
    return _render_author_edit(page, request)


@pages.get("/authors/OL{author_id}A/edit")
def author_edit(request: Request, author_id: str) -> Response:
    return _author_edit_GET(request, author_id)


@pages.get("/authors/OL{author_id}A/{name}/edit")
def author_edit_named(request: Request, author_id: str, name: str) -> Response:
    return _author_edit_GET(request, author_id, name)


@pages.post("/authors/OL{author_id}A/edit")
async def author_edit_post(request: Request, author_id: str) -> Response:
    return await _author_edit_POST(request, author_id)


@pages.post("/authors/OL{author_id}A/{name}/edit")
async def author_edit_post_named(request: Request, author_id: str, name: str) -> Response:
    return await _author_edit_POST(request, author_id, name)


def _author_rdf(page) -> Response:
    name = page.get("name") or ""
    if page.get("enumeration"):
        name += ", " + page.get("enumeration")
    body = render_jinja_template(
        "type/author/rdf.html.jinja",
        author=page,
        name=name,
        agent_type=page.foaf_agent(),
        auri="http://openlibrary.org" + page.key,
        photos=[photo for photo in (page.get("photos") or []) if photo and photo > 0],
    )
    return Response(body, media_type="application/rdf+xml")


def _author_rdf_data(request: Request, author_id: str, suffix: str = "") -> Response:
    page = _author_or_404(author_id)
    canonical = page.url() + suffix
    if request.url.path != canonical:
        url = request.url.replace(path=canonical)
        return RedirectResponse(f"{url.path}?{url.query}" if url.query else url.path, status_code=status.HTTP_301_MOVED_PERMANENTLY)
    return _author_rdf(page)


@pages.get("/authors/OL{author_id}A/photo")
def author_photo(request: Request, author_id: str) -> Response:
    page = _author_or_404(author_id)
    if page.type.key != "/type/author":
        return RedirectResponse(page.key, status_code=status.HTTP_303_SEE_OTHER)
    body = render_jinja_template(
        "covers/author_photo_manager.html.jinja",
        author=page,
        can_write=site.get().can_write(page.key),
    )
    return SitePage(body, page=PageMeta(title=_("Author photo")))


@router.post("/authors/OL{author_id}A/add-photo")
def author_add_photo(
    author_id: str,
    client_ip: ClientIpDep,
    file: Annotated[UploadFile | None, File()] = None,
    url: Annotated[str, Form()] = "",
) -> Response:
    page = _author_or_404(author_id)
    user = accounts.get_current_user()
    if user and user.is_read_only():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Patron not permitted to upload images")

    olid = page.key.split("/")[-1]
    data = None
    if file is not None and (file_data := file.file) and file_data.read(1):
        file_data.seek(0)
        validator = image_validator()
        try:
            validator.validate_extension(file.filename)
            validator.validate_size(file_data)
            validator.validate_image(file_data)
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
        data = file_data

    if url.strip() == "https://":
        url = ""

    result = upload_to_coverstore(IMAGE_KINDS["/type/author"].category, olid, data=data, source_url=url, author_key=user.key if user else None, ip=client_ip)
    if not (coverid := result.get("id")):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=result.get("message") or result.get("error") or "Upload failed")
    with web_ctx_ip(client_ip):
        kind = IMAGE_KINDS["/type/author"]
        kind.save(page, [coverid] + [image.id for image in kind.images(page)], new_id=coverid, url=url or None)
    return HTMLResponse("Saved!")


@router.get("/authors/OL{author_id}A.rdf")
def author_rdf(request: Request, author_id: str) -> Response:
    return _author_rdf_data(request, author_id)


@router.get("/authors/OL{author_id}A/{name}.rdf")
def author_rdf_named(request: Request, author_id: str, name: str) -> Response:
    return _author_rdf_data(request, author_id, ".rdf")
