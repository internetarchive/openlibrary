"""The /works and /books edit pages."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import web
from fastapi import APIRouter, Request, Response, status
from fastapi.responses import RedirectResponse
from markupsafe import Markup

from infogami.core.db import ValidationException
from infogami.infobase.client import ClientException
from openlibrary import accounts
from openlibrary.core.helpers import truncate
from openlibrary.core.jinja import get_jinja_env, render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.core.tags import is_nonfiction, tag_choices, tag_key_named, tag_picker, work_tag_keys, work_tag_summary
from openlibrary.fastapi.shared.dependencies import ClientIpDep  # noqa: TC001
from openlibrary.fastapi.shared.site_page import SitePage, SitePageRoute
from openlibrary.fastapi.shared.utils import set_flash_cookie
from openlibrary.i18n import gettext as _
from openlibrary.plugins.upstream.addbook import SaveBookHelper, encode_url_path, get_recaptcha
from openlibrary.plugins.upstream.spamcheck import is_spam
from openlibrary.plugins.upstream.utils import get_coverstore_public_url, get_identifier_config, get_language_name, vue_component_html, websafe
from openlibrary.utils.request_context import req_context, site

pages = APIRouter(route_class=SitePageRoute)


def _revision(value: str | None) -> int | None:
    return int(value) if value and value.isdigit() else None


def _get_work_or_edition(is_edition: bool, olid: str, revision: int | None):
    key = f"/books/OL{olid}M" if is_edition else f"/works/OL{olid}W"
    page = site.get().get(key, revision)
    if not page:
        return None, None
    if is_edition:
        edition = page
        work = (edition.works and edition.works[0]) or edition.make_work_from_orphaned_edition()
        return work, edition
    return page, None


def _permission_denied(request: Request, key: str) -> SitePage:
    body = render_jinja_template(
        "permission_denied.html.jinja",
        path=request.url.path,
        error=f"Permission denied to edit {key}.",
        user=accounts.get_current_user(),
        login_url="/account/login?redirect=" + request.url.path,
    )
    return SitePage(body, page=PageMeta(title=_("Permission Denied")), status_code=status.HTTP_403_FORBIDDEN)


def _message(title: str, message: str) -> SitePage:
    return SitePage(render_jinja_template("message.html.jinja", title=title, message=message), page=PageMeta(title=title))


def _edit_data(work, edition, request: Request) -> dict:
    user = accounts.get_current_user()
    is_librarian = bool(user and user.is_librarian())
    is_admin = bool(user and user.is_admin())
    is_super_librarian = bool(user and user.is_super_librarian_or_higher())
    is_privileged_user = bool(user and user.is_librarian_or_higher())

    work_config = get_identifier_config("work")
    edition_config = get_identifier_config("edition") if edition else None
    authors = [a.author for a in work.authors] if work.authors else []
    series = [{"name": s.series.name, "key": s.series.key, "position": s.position} for s in work.get("series", [])]
    work_identifiers_html = vue_component_html(
        "IdentifiersInput",
        attrs={
            "assigned-ids-string": work.get_identifiers().values(),
            "output-selector": "#hiddenWorkIdentifiers",
            "id-config-string": [dict(i) for i in work_config.identifiers],
            "input-prefix": "work--identifiers",
            "multiple": "true",
            "admin": str(is_super_librarian),
        },
    )
    edition_identifiers_html = ""
    if edition:
        assert edition_config
        popular = ["ocaid", "isbn_10", "isbn_13", "lccn", "librivox", "oclc_numbers", "project_gutenberg"]
        edition_identifiers_html = vue_component_html(
            "IdentifiersInput",
            attrs={
                "id-config-string": [dict(i) for i in edition_config.identifiers],
                "assigned-ids-string": edition.get_identifiers().values(),
                "input-prefix": "edition--identifiers",
                "output-selector": "#hiddenEditionIdentifiers",
                "multiple": "true",
                "popular-ids": popular,
                "admin": str(bool(user and user.can_edit_ocaid())),
            },
        )

    literary_forms_html = render_jinja_template(
        "forms/choice_list.html.jinja",
        name="work--literary_forms",
        rows=tag_choices("literary_forms", _("Not sure")),
        value=(work_tag_keys(work, "literary_forms") or [""])[0],
        labelled_by="label-literary-form",
        plain=True,
    )
    genres_html = render_jinja_template(
        "forms/tag_chips.html.jinja", name="work--genres", picker=tag_picker(work, "genres"), labelled_by="label-genres", clearable=True
    )

    mode = request.query_params.get("mode")
    if not edition or not work.key:
        title, alert_class, alert_message = _("Editing..."), "", ""
    elif mode == "found":
        title, alert_class = _("Add a little more?"), "info"
        alert_message = _(
            "We already know about the <b>%(year)s %(publisher)s edition</b> of <b>%(work_title)s</b>, but please, tell us more!",
            year=edition.publish_date,
            publisher="; ".join(edition.publishers),
            work_title=work.title,
        )
    elif mode == "add-work" and work.revision == 1 and work.edition_count == 1 and edition.revision == 1:
        title, alert_class = _("Add a little more?"), "thanks"
        alert_message = _("Thank you for adding that book! Any more information you could provide would be wonderful!")
    elif mode == "add-book" and edition.revision == 1:
        title, alert_class = _("Add a little more?"), "thanks"
        alert_message = _(
            "We already know about <b>%(work_title)s</b>, but not the <b>%(year)s %(publisher)s edition</b>. Thanks! Do you know any more about this edition?",
            work_title=work.title,
            year=edition.publish_date,
            publisher="; ".join(edition.publishers),
        )
    else:
        title, alert_class, alert_message = _("Editing..."), "", ""

    h = _helpers(req_context.get().lang or "en")
    cover_config_json = json.dumps({"key": (edition or work).type.key, "url": get_coverstore_public_url(), "selector": ".editionCover .bookCover img"})
    h.book_cover = lambda book, **kw: get_jinja_env().get_template("covers/book_cover.html.jinja").module.book_cover(book=book, h=h, **kw)
    h.change_cover = lambda book, **kw: (
        get_jinja_env().get_template("covers/change.html.jinja").module.change_cover(doc=book, user=user, cover_config_json=cover_config_json, **kw)
    )

    work_key = request.query_params.get("work_key")
    return {
        "work": work,
        "edition": edition,
        "recaptcha": get_recaptcha(),
        "mode": mode,
        "title": title,
        "alert_class": alert_class,
        "alert_message": alert_message,
        "work_config": work_config,
        "edition_config": edition_config,
        "authors": authors,
        "series": series,
        "work_identifiers_html": work_identifiers_html,
        "edition_identifiers_html": edition_identifiers_html,
        "literary_forms_html": literary_forms_html,
        "genres_html": genres_html,
        "work_tag_names": work_tag_summary(work),
        "form_action": f"?work_key={work_key}" if work_key else "",
        "user": user,
        "is_librarian": is_librarian,
        "is_admin": is_admin,
        "is_super_librarian": is_super_librarian,
        "is_privileged_user": is_privileged_user,
        "h": h,
        "edit_js": _edit_js,
    }


_JS_DIR = Path(__file__).resolve().parents[1] / "templates" / "jsdef"


def _edit_js(name: str) -> Markup:
    js = (_JS_DIR / f"{name}.js.txt").read_text()
    return Markup('<script type="text/javascript"><!--\n{}\n//--></script>').format(js)


def _helpers(lang: str = "en"):
    env = get_jinja_env()
    return SimpleNamespace(
        book_cover=lambda book, **kw: env.get_template("covers/book_cover.html.jinja").module.book_cover(book=book, **kw),
        change_cover=lambda book, **kw: env.get_template("covers/change.html.jinja").module.change_cover(doc=book, **kw),
        get_language_name=get_language_name,
        truncate=truncate,
        lang=lang,
        websafe=websafe,
        tag_key_named=tag_key_named,
        is_nonfiction=is_nonfiction,
    )


def _render_edit(work, edition, request: Request) -> SitePage:
    data = _edit_data(work, edition, request)
    body = render_jinja_template("books/edit.html.jinja", **data)
    return SitePage(body, page=PageMeta(title=data["work"].title, robots="noindex,nofollow"))


def _edit_get(request: Request, is_edition: bool, olid: str) -> Response:
    work, edition = _get_work_or_edition(is_edition, olid, _revision(request.query_params.get("v")))
    key = f"/books/OL{olid}M" if is_edition else f"/works/OL{olid}W"
    if not work:
        return RedirectResponse(key, status_code=status.HTTP_303_SEE_OTHER)
    if not site.get().can_write(key):
        return _permission_denied(request, key)
    canonical = (edition or work).url(suffix="/edit")
    if request.url.path != canonical:
        url = request.url.replace(path=canonical)
        return RedirectResponse(f"{url.path}?{url.query}" if url.query else url.path, status_code=status.HTTP_301_MOVED_PERMANENTLY)
    return _render_edit(work, edition, request)


def _form_data(form) -> dict:
    data = dict(form)
    for name in ("work--genres",):
        if name in form:
            data[name] = form.getlist(name)
    return data


async def _edit_post(request: Request, is_edition: bool, olid: str, client_ip: str) -> Response:
    work, edition = _get_work_or_edition(is_edition, olid, _revision(request.query_params.get("v")))
    key = f"/books/OL{olid}M" if is_edition else f"/works/OL{olid}W"
    if not work:
        return RedirectResponse(key, status_code=status.HTTP_303_SEE_OTHER)

    form = await request.form()
    data = _form_data(form)
    user = accounts.get_current_user()
    if is_spam(data, allow_privileged_edits=True, user=user):
        return _message("Oops", _("Something went wrong. Please try again later."))

    recap = get_recaptcha()
    if recap and not recap.validate_response(data.get("g-recaptcha-response"), client_ip):
        return _message(_("Recaptcha solution was incorrect"), _('Please <a href="javascript:history.back()">go back</a> and try again.'))

    try:
        SaveBookHelper(work, edition).save(web.storage(data))
    except (ClientException, ValidationException) as e:
        response = _render_edit(work, edition, request)
        set_flash_cookie(response, "error", str(e))
        return response

    work_key = request.query_params.get("work_key") or data.get("work_key")
    if work_key and isinstance(work_key, str) and work_key.startswith("/works/"):
        url = work_key
    elif edition:
        url = edition.url()
    else:
        url = work.url()
    return RedirectResponse(encode_url_path(url), status_code=status.HTTP_303_SEE_OTHER)


@pages.get("/works/OL{work_id}W/edit")
def work_edit(request: Request, work_id: str) -> Response:
    return _edit_get(request, False, work_id)


@pages.get("/works/OL{work_id}W/{name}/edit")
def work_edit_named(request: Request, work_id: str, name: str) -> Response:
    return _edit_get(request, False, work_id)


@pages.get("/books/OL{edition_id}M/edit")
def book_edit(request: Request, edition_id: str) -> Response:
    return _edit_get(request, True, edition_id)


@pages.get("/books/OL{edition_id}M/{name}/edit")
def book_edit_named(request: Request, edition_id: str, name: str) -> Response:
    return _edit_get(request, True, edition_id)


@pages.post("/works/OL{work_id}W/edit")
async def work_edit_post(request: Request, work_id: str, client_ip: ClientIpDep) -> Response:
    return await _edit_post(request, False, work_id, client_ip)


@pages.post("/works/OL{work_id}W/{name}/edit")
async def work_edit_post_named(request: Request, work_id: str, name: str, client_ip: ClientIpDep) -> Response:
    return await _edit_post(request, False, work_id, client_ip)


@pages.post("/books/OL{edition_id}M/edit")
async def book_edit_post(request: Request, edition_id: str, client_ip: ClientIpDep) -> Response:
    return await _edit_post(request, True, edition_id, client_ip)


@pages.post("/books/OL{edition_id}M/{name}/edit")
async def book_edit_post_named(request: Request, edition_id: str, name: str, client_ip: ClientIpDep) -> Response:
    return await _edit_post(request, True, edition_id, client_ip)
