"""The My Books pages for a patron."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response, status
from fastapi.responses import RedirectResponse
from markupsafe import Markup

from openlibrary import accounts
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.observations import get_observations
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.plugins.upstream.mybooks import RESULTS_PER_PAGE, MyBooksTemplate, PatronBooknotes, build_mybooks_docs, shelf_ids
from openlibrary.plugins.upstream.utils import icon_sprite_url, vue_component_html
from openlibrary.utils.dateutil import current_year
from openlibrary.utils.request_context import site

pages = APIRouter(route_class=SitePageRoute)


def _not_found(request: Request) -> SitePage:
    body = render_jinja_template("account/follows_notfound.html.jinja", path=request.url.path)
    return SitePage(body, page=PageMeta(title=_("Page not found")), status_code=status.HTTP_404_NOT_FOUND)


def _mybooks_layout(mb, content: Markup, request_path: str, title: str, request: Request) -> SitePage:
    pending_action_msg = mb.get_pending_action_banner(request.cookies.get("pending_action") or "") if mb.me else ""
    body = render_jinja_template(
        "account/view.html.jinja",
        mb=mb,
        content=content,
        header_title=title,
        page=None,
        header_count=None,
        share="",
        databar="",
        request_path=request_path,
        shelf_ids=shelf_ids(),
        year=current_year(),
        pending_action_msg=pending_action_msg,
    )
    return SitePage(body, page=PageMeta(title=title))


@pages.get("/people/{username}/books")
def mybooks_home_page(request: Request, username: str, user: CurrentUserDep) -> SitePage:
    if not site.get().get(f"/people/{username}"):
        return _not_found(request)

    mb = MyBooksTemplate(username, "mybooks")
    request_path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    docs = build_mybooks_docs(mb, request.cookies.get("s3"))
    reader = accounts.get_current_user()
    # Imported here: partials imports plugins.openlibrary.code, which runs setup() and imports partials again.
    from openlibrary.plugins.openlibrary.partials import get_book_carousel_data  # noqa: PLC0415

    ids = shelf_ids()

    def shelf_data(key: str, title: str, url: str, show_count: bool = True) -> dict:
        data = docs.get(key)
        return {
            "key": key,
            "title": title,
            "url": url,
            "carousel": get_book_carousel_data(
                books=data.docs,
                title=title,
                count=data.total_results if show_count else None,
                shelf=ids.get(key),
                url=url,
                key=key,
                full_path=request_path,
                user=reader,
            )
            if data
            else None,
        }

    readlog_url = f"/people/{username}/books/"
    shelves = []
    if mb.is_my_page:
        shelves.append(shelf_data("loans", _("Loans & History"), "/account/loans", show_count=False))
    if mb.is_my_page or mb.is_public:
        shelves += [
            shelf_data(key, title, readlog_url + key)
            for key, title in (
                ("currently-reading", _("Currently Reading")),
                ("want-to-read", _("Want to Read")),
                ("already-read", _("Already Read")),
                ("stopped-reading", _("Stopped Reading")),
            )
        ]

    shelved_count = sum((mb.counts or {}).get(key, 0) for key in ("currently-reading", "want-to-read", "already-read", "stopped-reading"))
    show_import_callout = mb.is_my_page and shelved_count < 25 and request.cookies.get("mb_import") != "1"

    showcase = Markup("")
    if mb.is_my_page or mb.is_public:
        cards = []
        for lst in mb.lists[:5]:
            info = lst.get_patron_showcase()
            covers = [url.replace("-S.jpg", "-M.jpg") if url else False for url in info["covers"]]
            cards.append({"url": lst.get_url(), "title": info["title"], "count": info["count"], "covers": covers})
        showcase = Markup(render_jinja_template("lists/showcase.html.jinja", lists=cards, username=username, icon_sprite=icon_sprite_url()))

    content = Markup(
        render_jinja_template(
            "account/mybooks.html.jinja",
            owners_page=mb.is_my_page,
            public=mb.is_public,
            show_import_callout=show_import_callout,
            shelves=shelves,
            showcase=showcase,
        )
    )
    title = _("My Books") if mb.is_my_page else _("Books")
    return _mybooks_layout(mb, content, request_path, title, request)


def _page_number(page: str) -> int:
    return int(page) if page.isdigit() and int(page) > 0 else 1


@pages.get("/people/{username}/books/notes")
def mybooks_notes_page(request: Request, username: str, user: CurrentUserDep, page: str = "1") -> Response:
    mb = MyBooksTemplate(username, key="notes")
    if not mb.is_my_page:
        return RedirectResponse(mb.user.key, status_code=status.HTTP_303_SEE_OTHER)
    page_number = _page_number(page)
    notes = PatronBooknotes(mb.user).get_notes(page=page_number)
    content = Markup(
        render_jinja_template(
            "account/notes.html.jinja",
            notes=notes,
            user=mb.user,
            num_found=mb.counts["notes"],
            page=page_number,
            results_per_page=RESULTS_PER_PAGE,
        )
    )
    request_path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return _mybooks_layout(mb, content, request_path, _("My Notes"), request)


@pages.get("/people/{username}/books/observations")
def mybooks_observations_page(request: Request, username: str, user: CurrentUserDep, page: str = "1") -> Response:
    mb = MyBooksTemplate(username, key="observations")
    if not mb.is_my_page:
        return RedirectResponse(mb.user.key, status_code=status.HTTP_303_SEE_OTHER)
    page_number = _page_number(page)
    observations = PatronBooknotes(mb.user).get_observations(page=page_number)
    reader = accounts.get_current_user()
    modals = {}
    for entry in observations:
        work = entry["work"]
        link = Markup('<a href="#" class="observations-modal-link">{}</a>').format(_("Update Reviews"))
        modal = Markup('<div class="observations-modal observations-update-link">') + link
        if reader:
            attrs = {
                "schema": dict(get_observations()),
                "observations": dict(work.get_users_observations(username)),
                "work-key": work.key,
                "username": username,
            }
            modal += Markup(
                '<ol-dialog id="{}-observations-modal-metadata-form" label="{}" label-close="{}" width="large" data-reload-id="{}-observations-list">'
            ).format(entry["work_id"], _("My Book Review"), _("Close"), entry["work_id"])
            modal += vue_component_html("ObservationForm", attrs=attrs, async_defer=True)
            modal += Markup("</ol-dialog>")
        modal += Markup("</div>")
        modals[entry["work_id"]] = modal
    content = Markup(
        render_jinja_template(
            "account/observations.html.jinja",
            observations=observations,
            user=mb.user,
            num_found=mb.counts["observations"],
            page=page_number,
            results_per_page=RESULTS_PER_PAGE,
            modals=modals,
        )
    )
    request_path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return _mybooks_layout(mb, content, request_path, _("My Reviews"), request)
