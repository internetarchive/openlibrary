"""The /works and /books HTML pages, their history/diff modes and data formats."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from markupsafe import Markup

from infogami.utils.view import thingrepr
from openlibrary import accounts
from openlibrary.core import formats
from openlibrary.core.helpers import affiliate_id, bookreader_host, datestr, extract_year, truncate
from openlibrary.core.jinja import get_jinja_env, render_jinja_template
from openlibrary.core.observations import get_observation_metrics_sync, get_observations
from openlibrary.core.shell.request import PageMeta
from openlibrary.core.source_records import get_source_html
from openlibrary.fastapi.shared.site_page import SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.plugins.upstream.code import prepare_book_page
from openlibrary.plugins.upstream.loan_status import LoanStatus
from openlibrary.plugins.upstream.mybooks import shelf_button_for
from openlibrary.plugins.upstream.utils import (
    commify_list,
    format_user_text,
    get_coverstore_public_url,
    get_language_name,
    get_preserve_intent_attrs,
    get_recent_author,
    is_http_url,
    item_image,
    markdown_excerpt,
    set_share_links,
    subject_name_to_key,
    urlencode,
    vue_component_html,
    websafe,
)
from openlibrary.utils.isbn import isbn_13_to_isbn_10
from openlibrary.utils.request_context import req_context, site

pages = APIRouter(route_class=SitePageRoute)
router = APIRouter()


def _render_affiliate_links(*args, **kwargs) -> str:
    from openlibrary.plugins.openlibrary.partials import render_affiliate_links  # noqa: PLC0415

    return render_affiliate_links(*args, **kwargs)


def _query_carousel(**kwargs) -> str:
    from openlibrary.plugins.openlibrary.partials import query_carousel  # noqa: PLC0415

    return query_carousel(**kwargs)


def _nearby_config(work_key: str, language: str | None):
    from openlibrary.plugins.openlibrary.partials import build_nearby_books_placeholder_config  # noqa: PLC0415

    return build_nearby_books_placeholder_config(work_key, language)


def _star_ratings_stats(work, **kwargs):
    return get_jinja_env().get_template("StarRatingsStats.html.jinja").module.star_ratings_stats(work=work, **kwargs)


def _star_ratings(work, edition=None, id="", user=None, h=None):
    return get_jinja_env().get_template("StarRatings.html.jinja").module.star_ratings(work=work, edition=edition, id=id, user=user, h=h)


def _observations_modal(work, link_markup, id, classes="", user=None, observation_form_html=""):
    return (
        get_jinja_env()
        .get_template("ObservationsModal.html.jinja")
        .module.observations_modal(work=work, link_markup=link_markup, id=id, classes=classes, user=user, observation_form_html=observation_form_html)
    )


def _modal_links_html(work, edition, page_url, path, user, share_links, user_book_note, observation_form_html, h, *, mobile=False):
    return (
        get_jinja_env()
        .get_template("type/edition/modal_links.html.jinja")
        .module.modal_links(
            work=work,
            edition=edition,
            page_url=page_url,
            mobile=mobile,
            user=user,
            share_links=share_links,
            user_note=user_book_note,
            path=path,
            observation_form_html=observation_form_html,
            h=h,
        )
    )


def _book_or_404(key: str, revision: int | None = None) -> Any:
    if not (page := site.get().get(key, revision)):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return page


def _revision(value: str | None) -> int | None:
    return int(value) if value and value.isdigit() else None


def _canonical_redirect(page, request: Request) -> RedirectResponse | None:
    canonical = page.url()
    if request.url.path != canonical:
        url = request.url.replace(path=canonical)
        return RedirectResponse(f"{url.path}?{url.query}" if url.query else url.path, status_code=status.HTTP_301_MOVED_PERMANENTLY)
    return None


def _loan_status_html(doc, *, user, redirect_to: str, debug: bool, **kwargs) -> Markup:
    status = LoanStatus.build(doc, user=user, redirect_to=redirect_to, debug=debug, **kwargs)
    return get_jinja_env().get_template("LoanStatus.html.jinja").module.loan_status(status=status)


def _share_description(page, work, edition) -> str:
    book = edition or page
    blurb = (book.get("description") if book else None) or (work.get("description") if work else None)
    if blurb:
        return markdown_excerpt(blurb)
    year = extract_year(book.get("publish_date") or "")
    publishers = ", ".join(book.get("publishers") or [])
    if year and publishers:
        published = _("Edition published in %(year)s by %(publishers)s", year=year, publishers=publishers)
    elif year:
        published = _("Edition published in %(year)s", year=year)
    elif publishers:
        published = _("Edition published by %(publishers)s", publishers=publishers)
    else:
        published = ""
    languages = ", ".join(lang.name for lang in (book.get("languages") or []) if lang.name and lang.key != "/languages/eng")
    return " · ".join(s for s in [published, languages] if s)


def _citation(page) -> str | None:
    try:
        fields = page.wp_citation_fields
    except Exception:  # noqa: BLE001 - wp_citation_fields assumes the page has works
        return None
    return " |".join([f"{k}={v}" for k, v in fields.items() if v]) if fields else None


def _helpers(user, request: Request, debug: bool) -> SimpleNamespace:
    path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return SimpleNamespace(
        affiliate_id=affiliate_id,
        bookreader_host=bookreader_host,
        commify_list=commify_list,
        format_user_text=format_user_text,
        get_language_name=get_language_name,
        get_preserve_intent_attrs=get_preserve_intent_attrs,
        get_source_html=get_source_html,
        is_http_url=is_http_url,
        isbn_13_to_isbn_10=isbn_13_to_isbn_10,
        lang=req_context.get().lang or "en",
        loan_status=lambda doc, **kwargs: _loan_status_html(doc, user=user, redirect_to=path, debug=debug, **kwargs),
        query_carousel=_query_carousel,
        subject_name_to_key=subject_name_to_key,
        thingrepr=thingrepr,
        truncate=truncate,
        urlencode=urlencode,
        viewbook="//%s/stream/XXX?ref=ol" % bookreader_host(),
        websafe=websafe,
    )


def _observation_form_html(work, user) -> Markup:
    username = user.key.split("/")[-1]
    return vue_component_html(
        "ObservationForm",
        attrs={
            "schema": dict(get_observations()),
            "observations": dict(work.get_users_observations(username)),
            "work-key": work.key,
            "username": username,
        },
        async_defer=True,
    )


def _modal_links_for(page_url, work, edition, user, share_links, user_book_note, h, request: Request, observation_form_html, *, mobile: bool) -> Markup:
    return _modal_links_html(
        work,
        edition,
        page_url,
        request.url.path,
        user,
        share_links,
        user_book_note,
        observation_form_html,
        h,
        mobile=mobile,
    )


def _render_book_page(page, request: Request) -> Response:
    user = accounts.get_current_user()
    is_librarian = bool(user and user.is_librarian())
    is_privileged_user = bool(user and user.is_super_librarian_or_higher())
    debug = "debug" in request.query_params
    h = _helpers(user, request, debug)

    ctx = prepare_book_page(page, request.query_params, user)
    work, edition = ctx.work, ctx.edition
    authors = (work.get_authors() if work else []) or edition.get_authors()
    title_suffix = "by " + authors[0].name if authors else ""
    pub_year = (work.first_publish_year if work else None) or extract_year(edition.get("publish_date") or "")
    title = " ".join(s for s in [edition.get("title", "") or (work.title if work else ""), f"({pub_year})" if pub_year else "", title_suffix] if s)
    title_with_site = _("%(page_title)s | Open Library", page_title=title)
    meta_cover_url = item_image((edition or work).get_cover_url("L"), default="https://openlibrary.org/static/images/icons/avatar_book-sm.png")
    description = _share_description(page, work, edition)
    canonical_url = str(request.base_url).rstrip("/") + request.url.path
    home = str(request.base_url).rstrip("/")
    page_url = page.url()
    share_url = home + (edition or work).key
    ctx_share = SimpleNamespace()
    set_share_links(url=canonical_url, title=title, view_context=ctx_share)
    share_links = ctx_share.share_links

    reader_observations = get_observation_metrics_sync(work.key) if ctx.show_observations else {}

    prices = edition.key.startswith("/books/")
    isbn_13 = edition.get_isbn13() or None
    isbn_10 = edition.get_isbn10() or None
    asin = None
    if edition.get("identifiers") and edition.identifiers.get("amazon"):
        asin = edition.identifiers.amazon[0]
    if isbn_10 and not asin:
        asin = isbn_10
    first_author = (authors[0].name or None) if authors else None
    affiliate_links = Markup(_render_affiliate_links(edition.title, isbn_13, asin, prices, author=first_author))

    shelf_badge = None
    if page.type.key == "/type/work" or page.get("works"):
        shelf_badge = shelf_button_for(page, variant="icon", size="large")
    shelf_button_html = shelf_button_for(edition or work)
    star_ratings_stats_mobile = _star_ratings_stats(work, mobile=True, ratings=False)
    star_ratings_form = _star_ratings(work, edition=edition, user=user, h=h) if work else Markup("")
    cover_config_json = json.dumps({"key": page.type.key, "url": get_coverstore_public_url(), "selector": ".edition-cover .bookCover img"})
    loan_status_html = _loan_status_html(
        page, user=user, redirect_to=request.url.path, debug=debug, is_book_page=True, check_loan_status=True, lending_state=ctx.lending_state
    )
    notes_username = user and user.key.split("/")[-1]
    user_book_note = work.get_users_notes(notes_username, edition.key.split("/")[-1]) if (notes_username and work and edition) else None
    observation_form_html = _observation_form_html(work, user) if (work and user) else Markup("")
    modal_links_desktop = _modal_links_for(share_url, work, edition, user, share_links, user_book_note, h, request, observation_form_html, mobile=False)
    modal_links_mobile = _modal_links_for(share_url, work, edition, user, share_links, user_book_note, h, request, observation_form_html, mobile=True)

    add_review_modal = Markup("")
    if ctx.show_observations and work and user:
        link_markup = Markup('<a href="javascript:;" class="observations-modal-link">%s</a>') % _("+ Add your community review")
        add_review_modal = _observations_modal(work, link_markup, "stats", classes="stats", user=user, observation_form_html=observation_form_html)

    databar = {
        "author_link": Markup(get_recent_author(page).render_link()) if get_recent_author(page) else None,
        "date": datestr(page.last_modified) if page.last_modified else "",
        "history_url": f"{page.key}?m=history",
        "edit_url": f"{page.key}?m=edit",
        "show_edit": not page.is_fake_record(),
    }
    data_ids = {}
    if work and work.key:
        data_ids["work"] = work.key
    if edition and edition.key:
        data_ids["edition"] = edition.key

    nearby_books_html = Markup("")
    if work and work.key:
        lang_obj = edition.get("languages")[0] if edition and edition.get("languages") else None
        nearby_lang = (lang_obj.key if hasattr(lang_obj, "key") else str(lang_obj)).split("/")[-1] if lang_obj else None
        nearby_books_html = Markup(render_jinja_template("RawQueryCarouselPlaceholder.html.jinja", **_nearby_config(work.key, nearby_lang)))
    fill_drawer_html = Markup("")
    if ctx.fill_slots:
        fill_drawer_html = Markup(render_jinja_template("books/fill/drawer.html.jinja", olid=edition.key.split("/")[-1], url=ctx.fill_url))

    body = render_jinja_template(
        "books/view.html.jinja",
        page=page,
        book_page_context=ctx,
        reader_observations=reader_observations,
        affiliate_links=affiliate_links,
        loan_status_html=loan_status_html,
        modal_links_desktop=modal_links_desktop,
        modal_links_mobile=modal_links_mobile,
        share_links=share_links,
        shelf_badge=shelf_badge,
        shelf_button_html=shelf_button_html,
        star_ratings_stats_mobile=star_ratings_stats_mobile,
        star_ratings_form=star_ratings_form,
        cover_config_json=cover_config_json,
        page_url=page_url,
        domain=request.url.netloc,
        path=request.url.path,
        databar=databar,
        add_review_modal_html=add_review_modal,
        data_ids=data_ids,
        component_times={"TotalTime": 0.0},
        nearby_books_html=nearby_books_html,
        fill_drawer_html=fill_drawer_html,
        is_librarian=is_librarian,
        is_privileged_user=is_privileged_user,
        user=user,
        is_bot=req_context.get().is_bot,
        debug=debug,
        wp_citation=_citation(page),
        cur_v=request.query_params.get("v"),
        h=h,
    )

    preload_src = page.get_cover_url("M") or "/static/images/icons/avatar_book.png"
    preload_lg = page.get_cover_url("L") or "/static/images/icons/avatar_book-lg.png"
    metatags = (
        Markup('<meta property="og:title" content="{}">').format(title_with_site),
        Markup('<meta property="og:type" content="books.book">'),
        Markup('<meta property="og:image" content="{}">').format(meta_cover_url or ""),
        Markup('<meta property="og:url" content="{}">').format(canonical_url),
        Markup('<meta property="og:site_name" content="Open Library">'),
        Markup('<meta property="og:description" content="{}">').format(description),
        Markup('<link rel="preload" as="image" href="{}" imagesrcset="{} 2x" fetchpriority="high">').format(preload_src, preload_lg),
    )
    return SitePage(body, page=PageMeta(title=title, cssfile="book", description=description, metatags=metatags))


def _history(page, request: Request) -> Response:
    page_param = request.query_params.get("page", "1")
    page_number = int(page_param) if page_param.isdigit() and int(page_param) > 0 else 1
    limit = 20
    history = site.get().versions({"key": page.key, "limit": limit, "offset": (page_number - 1) * limit})
    total_pages = max(1, (page.revision + limit - 1) // limit)
    name = page.get("title") or page.get("name") or page.key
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


def _diff(page, request: Request) -> Response:
    b_revision = _revision(request.query_params.get("b")) or page.revision
    a_revision = _revision(request.query_params.get("a"))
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

    title = page.get("title") or page.key
    body = render_jinja_template("diff.html.jinja", page=page, title=title, a=a, b=b, a_revision=a_revision, b_revision=b_revision, diffs=diffs)
    return SitePage(body, page=PageMeta(title=_("Diff on %s", page.key), robots="noindex,nofollow"))


def _book_page(request: Request, key: str) -> Response:
    page = _book_or_404(key, _revision(request.query_params.get("v")))
    if page.type.key == "/type/delete":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    if page.type.key == "/type/redirect" and page.location and not page.location.startswith(("http://", "://")):
        return RedirectResponse(page.location, status_code=status.HTTP_303_SEE_OTHER)
    if redirect := _canonical_redirect(page, request):
        return redirect

    mode = request.query_params.get("m")
    if mode == "edit":
        return RedirectResponse(page.url() + "/edit", status_code=status.HTTP_303_SEE_OTHER)
    if mode == "history":
        return _history(page, request)
    if mode == "diff":
        return _diff(page, request)
    if mode not in (None, "view"):
        return RedirectResponse(page.url(), status_code=status.HTTP_303_SEE_OTHER)
    return _render_book_page(page, request)


def _book_data(request: Request, key: str, suffix: str) -> Response:
    page = _book_or_404(key, _revision(request.query_params.get("v")))
    canonical = page.url() + suffix
    if request.url.path != canonical:
        url = request.url.replace(path=canonical)
        return RedirectResponse(f"{url.path}?{url.query}" if url.query else url.path, status_code=status.HTTP_301_MOVED_PERMANENTLY)
    data = page.dict() if hasattr(page, "dict") else dict(page)
    if suffix == ".json":
        return JSONResponse(data)
    return Response(formats.dump(data, "yml"), media_type="text/yaml")


def _book_rdf(page) -> Response:
    body = render_jinja_template("type/edition/rdf.html.jinja", edition=page)
    return Response(body, media_type="application/rdf+xml; charset=utf-8")


@pages.get("/works/OL{work_id}W")
def work_page(request: Request, work_id: str) -> Response:
    return _book_page(request, f"/works/OL{work_id}W")


@pages.get("/works/OL{work_id}W/{name}")
def work_page_named(request: Request, work_id: str, name: str) -> Response:
    return _book_page(request, f"/works/OL{work_id}W")


@pages.get("/books/OL{edition_id}M")
def book_page(request: Request, edition_id: str) -> Response:
    return _book_page(request, f"/books/OL{edition_id}M")


@pages.get("/books/OL{edition_id}M/{name}")
def book_page_named(request: Request, edition_id: str, name: str) -> Response:
    return _book_page(request, f"/books/OL{edition_id}M")


@router.get("/books/OL{edition_id}M.json")
def book_json(request: Request, edition_id: str) -> Response:
    return _book_data(request, f"/books/OL{edition_id}M", ".json")


@router.get("/books/OL{edition_id}M/{name}.json")
def book_json_named(request: Request, edition_id: str, name: str) -> Response:
    return _book_data(request, f"/books/OL{edition_id}M", ".json")


@router.get("/books/OL{edition_id}M.yml")
def book_yml(request: Request, edition_id: str) -> Response:
    return _book_data(request, f"/books/OL{edition_id}M", ".yml")


@router.get("/books/OL{edition_id}M/{name}.yml")
def book_yml_named(request: Request, edition_id: str, name: str) -> Response:
    return _book_data(request, f"/books/OL{edition_id}M", ".yml")


@router.get("/books/OL{edition_id}M.rdf")
def book_rdf(request: Request, edition_id: str) -> Response:
    page = _book_or_404(f"/books/OL{edition_id}M", _revision(request.query_params.get("v")))
    canonical = page.url() + ".rdf"
    if request.url.path != canonical:
        url = request.url.replace(path=canonical)
        return RedirectResponse(f"{url.path}?{url.query}" if url.query else url.path, status_code=status.HTTP_301_MOVED_PERMANENTLY)
    return _book_rdf(page)


@router.get("/books/OL{edition_id}M/{name}.rdf")
def book_rdf_named(request: Request, edition_id: str, name: str) -> Response:
    return book_rdf(request, edition_id)


def _opds(page) -> Response:
    from openlibrary.plugins.openlibrary.opds import OPDSEntry  # noqa: PLC0415

    return Response(OPDSEntry(page).to_string(), media_type="application/atom+xml;profile=opds")


@router.get("/books/OL{edition_id}M.opds")
def book_opds(request: Request, edition_id: str) -> Response:
    page = _book_or_404(f"/books/OL{edition_id}M", _revision(request.query_params.get("v")))
    canonical = page.url() + ".opds"
    if request.url.path != canonical:
        url = request.url.replace(path=canonical)
        return RedirectResponse(f"{url.path}?{url.query}" if url.query else url.path, status_code=status.HTTP_301_MOVED_PERMANENTLY)
    return _opds(page)


@router.get("/books/OL{edition_id}M/{name}.opds")
def book_opds_named(request: Request, edition_id: str, name: str) -> Response:
    return book_opds(request, edition_id)
