"""The /books/add page and its POST."""

from __future__ import annotations

import html
from typing import Annotated, Any, cast

import web
from fastapi import APIRouter, Query, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse

from openlibrary import accounts
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.dependencies import ClientIpDep  # noqa: TC001
from openlibrary.fastapi.shared.site_page import SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.plugins.upstream import addbook as legacy_addbook
from openlibrary.plugins.upstream import spamcheck, utils
from openlibrary.plugins.upstream.addbook import AddBookHandler, DocSaveHelper, encode_url_path, new_doc
from openlibrary.utils.request_context import site, web_ctx_ip

pages = APIRouter(route_class=SitePageRoute)


def can_add_web_book_url() -> bool:
    return legacy_addbook.can_add_web_book_url()


def can_edit_ocaid() -> bool:
    return legacy_addbook.can_edit_ocaid()


def get_recaptcha():
    return legacy_addbook.get_recaptcha()


def is_valid_web_book_url(url: str) -> bool:
    return legacy_addbook.is_valid_web_book_url(url)


def copy_scan_cover(edition: Any, *, user: Any) -> int | None:
    return legacy_addbook.copy_scan_cover(edition, user=user)


def is_spam(i: Any) -> bool:
    return spamcheck.is_spam(i, allow_privileged_edits=True)


def find_matches(i: web.utils.Storage) -> Any:
    return AddBookHandler().find_matches(i)


def _can_write() -> bool:
    current = site.get()
    can_write = getattr(current, "can_write", None)
    return True if can_write is None else bool(can_write("/books/add"))


def _see_other(url: str) -> RedirectResponse:
    return RedirectResponse(encode_url_path(url), status_code=status.HTTP_303_SEE_OTHER)


def _message(title: str, message: str) -> SitePage:
    body = render_jinja_template("message.html.jinja", title=title, message=message)
    return SitePage(body, page=PageMeta(title=title))


def _render_add_page(
    work: Any,
    authors: list[Any],
    user: Any,
    recaptcha: Any,
) -> SitePage:
    body = render_jinja_template(
        "books/add.html.jinja",
        work=work,
        authors=authors,
        user=user,
        recaptcha=recaptcha,
        can_edit_ocaid=bool(user and getattr(user, "can_edit_ocaid", None) and user.can_edit_ocaid()),
        is_librarian=bool(user and getattr(user, "is_librarian_or_higher", None) and user.is_librarian_or_higher()),
    )
    return SitePage(body, page=PageMeta(title=_("Add a book")))


def _render_check_page(i: web.utils.Storage, matches: list[Any], recaptcha: Any) -> SitePage:
    body = render_jinja_template("books/check.html.jinja", d=i, matches=matches, recaptcha=recaptcha)
    return SitePage(body, page=PageMeta(title=_("Add a book")))


@pages.get("/books/add")
def add_book_form(
    work: Annotated[str | None, Query()] = None,
    author: Annotated[str | None, Query()] = None,
) -> Response:
    if not _can_write():
        return _see_other("/account/login?redirect=/books/add")

    current = site.get()
    work_doc = current.get(work) if work else None
    author_doc = current.get(author) if author else None

    authors: list[Any] = []
    if work_doc and work_doc.authors:
        authors = [a.author for a in work_doc.authors]
    if author_doc and author_doc not in authors:
        authors.append(author_doc)

    return _render_add_page(work_doc, authors, accounts.get_current_user(), get_recaptcha())


def _make_edition(work: Any, i: web.utils.Storage) -> Any:
    edition = new_doc(
        "/type/edition",
        works=[{"key": work.key}],
        title=i.title,
        publishers=[i.publisher],
        publish_date=i.publish_date,
    )
    if i.get("web_book_url"):
        edition.set_provider_data({"url": i.web_book_url, "format": "web"})
    if i.get("id_name") and i.get("id_value"):
        edition.set_identifiers([{"name": i.id_name, "value": i.id_value}])
    return edition


def _form_storage(request: Request, form: Any) -> web.utils.Storage:
    data: dict[str, str] = dict(request.query_params.multi_items())
    data.update({key: value for key, value in form.multi_items() if isinstance(value, str)})
    defaults = {
        "title": "",
        "book_title": "",
        "publisher": "",
        "publish_date": "",
        "id_name": "",
        "id_value": "",
        "web_book_url": "",
        "_test": "false",
    }
    return web.storage({**defaults, **data})


@pages.post("/books/add")
async def add_book(request: Request, client_ip: ClientIpDep) -> Response:
    form = await request.form()
    i = _form_storage(request, form)
    i.title = i.book_title

    if is_spam(i):
        return _message("Oops", "Something went wrong. Please try again later.")

    i.web_book_url = i.web_book_url.strip()
    if not is_valid_web_book_url(i.web_book_url):
        return _message(_("Invalid Book URL"), _("Please enter a valid URL starting with http:// or https://"))

    if i.id_name == "ocaid" and i.id_value and not can_edit_ocaid():
        return _message(_("Permission denied"), _("You are not allowed to add an Internet Archive ID."))

    if i.web_book_url and not can_add_web_book_url():
        return _message(_("Permission denied"), _("You are not allowed to add a Book URL."))

    # After the cheap checks, so a typo there doesn't spend the single-use captcha token.
    recap = get_recaptcha()
    # Fail closed: bots flood new books during reCAPTCHA outages, and a new account can wait.
    if recap and not recap.validate_response(i.get("g-recaptcha-response"), client_ip, fail_open=False):
        return _message(
            "Recaptcha solution was incorrect",
            'Please <a href="javascript:history.back()">go back</a> and try again.',
        )

    i = cast(web.utils.Storage, utils.unflatten(i))
    # create_authors_from_form_data zips these two lists, so they must be filtered together.
    author_rows = [(author, name) for author, name in zip(i.get("authors") or [], i.get("author_names") or []) if author.get("author", {}).get("key", "").strip()]
    i.authors = [author for author, _ in author_rows]
    i.author_names = [name for _, name in author_rows]
    saveutil = DocSaveHelper()
    created_author = saveutil.create_authors_from_form_data(i.authors, i.author_names, _test=i._test == "true")
    match = None if created_author else find_matches(i)

    if i._test == "true" and not isinstance(match, list):
        if match:
            key = html.escape(match.key)
            return HTMLResponse(f'Matched <a href="{key}">{key}</a>')
        return HTMLResponse("No match found")

    if isinstance(match, list):
        # multiple matches
        # The choice re-posts here, and captcha tokens are single-use, so it needs its own.
        return _render_check_page(i, match, recap)

    if match and match.key.startswith("/books"):
        # exact work and edition match; match is an Edition
        if i.web_book_url:
            match.provider = [{"url": i.web_book_url, "format": "web"}]
        return _see_other(match.url("/edit?mode=found"))

    with web_ctx_ip(client_ip):
        comment = _("Added new book.")
        if match and match.key.startswith("/works"):
            edition = _make_edition(match, i)
            saveutil.save(edition)
            saveutil.commit(comment=comment, action="add-book")
            copy_scan_cover(edition, user=accounts.get_current_user())
            return _see_other(edition.url("/edit?mode=add-book"))

        work_data = {"title": i.title}
        if i.authors:
            work_data["authors"] = i.authors
        work = new_doc("/type/work", **work_data)
        edition = _make_edition(work, i)
        saveutil.save(work)
        saveutil.save(edition)
        saveutil.commit(comment=comment, action="add-book")
        copy_scan_cover(edition, user=accounts.get_current_user())
        return _see_other(edition.url("/edit?mode=add-work"))
