"""What the /tasks pages fetch after load (the "happening now" feed, and the dashboard's rows that <ol-task-rows> polls for),
and the /tasks/admin pages, where the community projects are run."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from urllib.parse import quote

import web
from fastapi import APIRouter, Depends, Form, HTTPException, Path, Query, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel

from openlibrary.contribute import book_page, feed, initiatives, manage, save, tasks
from openlibrary.contribute.field_guides import get_field_guides
from openlibrary.contribute.rows import TaskRowsResponse
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.core.shell.user import ShellUser
from openlibrary.fastapi.auth import AuthenticatedUser, require_authenticated_user
from openlibrary.fastapi.shared.dependencies import ClientIpDep  # noqa: TC001
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.fastapi.shared.utils import FlashType, set_flash_cookie
from openlibrary.i18n import gettext as _
from openlibrary.plugins.openlibrary import contribute
from openlibrary.plugins.upstream import spamcheck
from openlibrary.utils.request_context import site, web_ctx_ip

router = APIRouter()


def require_project_manager(request: Request, user: CurrentUserDep) -> ShellUser:
    """Whoever may run the community projects: super-librarians and admins, as `User.can_manage_tasks` has it.

    A visitor is sent to log in and back; a member without the role gets a 403.
    """
    if user is None:
        raise HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": f"/account/login?redirect={quote(request.url.path)}"})
    if not user.is_super_librarian:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only super-librarians and admins can manage community projects")
    return user


ProjectManagerDep = Annotated[ShellUser, Depends(require_project_manager)]

# On the router, so a page added here can't be left ungated.
pages = APIRouter(route_class=SitePageRoute, dependencies=[Depends(require_project_manager)])
# The pages anyone may read, visitors included.
public_pages = APIRouter(route_class=SitePageRoute)


def admin_page(title: str) -> PageMeta:
    """The shell values every /tasks/admin page shares: the Tasks stylesheet, and kept out of search engines."""
    return PageMeta(title=title, cssfile="contribute", bodyclass=("contribute-body",), robots="noindex")


class FeedRow(BaseModel):
    id: str
    key: str
    title: str
    authors: str
    cover_url: str
    kind: str
    action: str
    editor: str
    editor_key: str
    comment: str
    timestamp: str


class FeedResponse(BaseModel):
    rows: list[FeedRow]


# Plain def: the Valkey read is blocking I/O, so it runs in the threadpool rather than on the event loop.
@router.get("/tasks/feed.json", response_model=FeedResponse)
def tasks_feed(
    limit: Annotated[int, Query(gt=0, le=50)] = 20,
    offset: Annotated[int, Query(ge=0, description="Where in the rotation to start.")] = 0,
) -> FeedResponse:
    """Recent human edits to catalog records as rows for the Tasks page feed, rotated and restamped back from now."""
    rows = feed.recent_rows(limit, offset)
    return FeedResponse(rows=[FeedRow(**r) for r in rows])


# Plain def: the Valkey read and the edition loads are blocking I/O, so they run in the threadpool.
@router.get("/tasks/rows.json", response_model=TaskRowsResponse, include_in_schema=False)
def tasks_rows(
    _user: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
    task: Annotated[str, Query(description="The dashboard filter; unknown values mean all tasks.")] = "",
    initiative: Annotated[str, Query(description="The initiative's slug; unknown values mean the headline one.")] = "",
) -> TaskRowsResponse | Response:
    """The dashboard's rows for <ol-task-rows>: 202 with no body while the pool is still being built.

    Internal: the shape follows the component and can change without notice.
    """
    if (rows := contribute.build_task_rows(contribute.normalize_filter(task), contribute.get_initiative(initiative))) is None:
        return Response(status_code=202)
    return TaskRowsResponse.model_validate({"rows": rows})


SignedInDep = Annotated[AuthenticatedUser, Depends(require_authenticated_user)]


def get_fill_edition(
    olid: Annotated[str, Path(pattern=r"^OL\d+M$", description="The edition, as on its book page.")],
    field: Annotated[str, Path(description="One of the fields a book page asks for.")],
    _user: SignedInDep,
) -> Any:
    """The edition a book page's drawer is filling in, at its latest revision. 404 for a field the book page doesn't ask
    for. Takes the member so a visitor gets a 401 before any record is read."""
    if field not in book_page.FIELDS or not (edition := book_page.latest(site.get(), f"/books/{olid}")) or edition.type.key != "/type/edition":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Nothing to fill in here")
    return edition


FillEditionDep = Annotated[Any, Depends(get_fill_edition)]


def fill_form(edition: Any, field: str, user: AuthenticatedUser, trail: dict[str, str], **context: Any) -> HTMLResponse:
    """One field's form, with the run's checklist and the field "Skip" moves on to."""
    open_now = book_page.open_fields(edition, site.get(), user.user_key)
    data = contribute.build_fill_context(
        edition,
        field,
        steps=contribute.build_fill_steps(field, open_now, trail),
        trail=book_page.format_trail(trail),
        skip_to=book_page.next_field(open_now, trail, field),
        **context,
    )
    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT if context.get("error") else status.HTTP_200_OK
    return HTMLResponse(render_jinja_template("contribute/fill.html.jinja", data=data), status_code=status_code)


def fill_next(edition: Any, field: str, outcome: str, user: AuthenticatedUser, trail: dict[str, str], value: str = "") -> HTMLResponse:
    """After a field is dealt with, the next open field on the edition under a receipt for this one; once none is left, the run's summary."""
    trail = trail | {field: outcome}
    # The edition was read before the save, so the field just answered still looks empty on it.
    open_now = [f for f in book_page.open_fields(edition, site.get(), user.user_key) if f != field]
    if nxt := book_page.next_field(open_now, trail):
        return fill_form(edition, nxt, user, trail, receipt=contribute.build_fill_receipt(field, outcome, value))
    done = contribute.build_fill_done(field, outcome, value, trail, contribute.build_fill_steps("", open_now, trail))
    return HTMLResponse(render_jinja_template("contribute/fill_done.html.jinja", data=done))


# Plain defs: the record, its other editions and the save are blocking I/O, so they run in the threadpool.
@router.get(f"{book_page.URL}/{{olid}}/{{field}}", response_class=HTMLResponse, include_in_schema=False)
def tasks_fill(field: str, edition: FillEditionDep, user: SignedInDep, trail: str = "") -> HTMLResponse:
    """One empty field's question and answer form, for the drawer on the edition's own page. ``trail`` is what this run
    of the drawer has done so far (``book_page.parse_trail``)."""
    run = book_page.parse_trail(trail)
    if not tasks.is_missing(edition, field):
        return fill_next(edition, field, "filled", user, run)
    run.pop(field, None)
    return fill_form(edition, field, user, run)


class FillAnswer(BaseModel):
    """The drawer's form. ``then`` is the button pressed: save the answer, or note that it couldn't be found."""

    value: str = ""
    note: str = ""
    then: Literal["save", "notfound"] = "save"
    trail: str = ""


@router.post(f"{book_page.URL}/{{olid}}/{{field}}", response_class=HTMLResponse, include_in_schema=False)
def tasks_fill_save(field: str, edition: FillEditionDep, form: Annotated[FillAnswer, Form()], user: SignedInDep, client_ip: ClientIpDep) -> HTMLResponse:
    """Save the drawer's answer as a normal edit, the way a task page does, and move on. 422 hands the form back with what was wrong."""
    # Same check as the edit form and the task page; it also stops read-only and blocked accounts.
    if spamcheck.is_spam(web.storage(form.model_dump()), allow_privileged_edits=True):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This edit can't be saved")
    run = book_page.parse_trail(form.trail)
    if not tasks.is_missing(edition, field):
        return fill_next(edition, field, "filled", user, run)
    if form.then == "notfound":
        initiatives.record_not_found(site.get(), edition.key, field, user.user_key, form.note, door=book_page.DOOR)
        return fill_next(edition, field, "notfound", user, run)
    initiative = initiatives.listing(edition.key, field)
    try:
        with web_ctx_ip(client_ip):
            save.save_answer(
                edition, field, form.value, get_field_guides()[field].label, form.note, initiative=initiative.slug if initiative else "", door=book_page.DOOR
            )
    except save.InvalidAnswer as e:
        return fill_form(edition, field, user, run, error=str(e), value=form.value, note=form.note)
    return fill_next(edition, field, "saved", user, run, value=contribute.format_answer(field, form.value))


class FillUndo(BaseModel):
    """The receipt's Undo: the answer it shows, and the run it belongs to."""

    value: str = ""
    trail: str = ""


@router.post(f"{book_page.URL}/{{olid}}/{{field}}/undo", response_class=HTMLResponse, include_in_schema=False)
def tasks_fill_undo(field: str, edition: FillEditionDep, form: Annotated[FillUndo, Form()], user: SignedInDep, client_ip: ClientIpDep) -> HTMLResponse:
    """Take back the answer just saved for ``field`` and ask for it again, holding the old answer. 409 when someone
    edited the edition since, or the record no longer holds that answer; nothing changes then."""
    run = book_page.parse_trail(form.trail)
    run.pop(field, None)
    with web_ctx_ip(client_ip):
        undone = save.undo_answer(edition, field, form.value, get_field_guides()[field].label, user.user_key)
    if not undone:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Not undone")
    # Read again: the question's scope line describes the edition, and the one above still holds the answer.
    edition = book_page.latest(site.get(), edition.key)
    return fill_form(edition, field, user, run, value=form.value, undone=field)


def find_project(slug: str) -> initiatives.Initiative:
    """Any project by its slug, whatever its status. Read fresh: a page loaded right after a change must show it."""
    if not (initiative := next((i for i in initiatives.every(initiatives.read_definitions(site.get())) if i.slug == slug), None)):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such project")
    return initiative


def back_to_project(slug: str, kind: FlashType, message: str) -> RedirectResponse:
    """Back to the project's page after a change, with what happened as a banner."""
    response = RedirectResponse(f"{manage.BASE_URL}/{slug}", status_code=status.HTTP_303_SEE_OTHER)
    set_flash_cookie(response, kind, message)
    return response


def change_project(slug: str, user: ShellUser, client_ip: str, rev: str, action: str, changes: dict, done: str) -> RedirectResponse:
    try:
        # The store stamps a write with web.ctx.ip, which a FastAPI worker thread doesn't have.
        with web_ctx_ip(client_ip):
            if action == "headline":
                initiatives.set_headline(site.get(), slug, user.key, rev)
            else:
                initiatives.change(site.get(), slug, changes, user.key, action, rev)
    except initiatives.Conflict:
        return back_to_project(slug, "error", _("Someone else changed this project while you had it open. Check it below, then try again."))
    return back_to_project(slug, "note", done)


@public_pages.get("/tasks/faq")
async def tasks_faq() -> SitePage:
    """Answers for the people doing tasks: what an answer covers, skipping versus "I couldn't find it", and how projects work."""
    body = render_jinja_template("contribute/faq.html.jinja")
    return SitePage(body, page=PageMeta(title=_("Tasks FAQ"), cssfile="contribute", bodyclass=("contribute-body",)))


# Plain defs: the gaps come from Valkey and the counts from the store, both blocking.
@pages.get("/tasks/admin")
def tasks_admin() -> SitePage:
    """Every community project, whatever its status, with how far along it is."""
    body = render_jinja_template("contribute/admin/index.html.jinja", page=manage.build_index())
    return SitePage(body, page=admin_page(_("Community projects")))


class NewProject(BaseModel):
    """The create form. Every field is text, so a bad value comes back as a message on the form, not a 422."""

    title: str = ""
    description: str = ""
    fields: list[str] = []
    source: str = ""
    books: str = ""
    list_url: str = ""
    size: str = ""
    starts: str = ""
    ends: str = ""
    goal: str = ""


def new_project_page(form: dict, status_code: int = status.HTTP_200_OK) -> SitePage:
    body = render_jinja_template("contribute/admin/new.html.jinja", page=form)
    return SitePage(body, page=admin_page(_("New project")), status_code=status_code)


# Declared before the {slug} routes, which would otherwise take "new" for a project.
@pages.get("/tasks/admin/new")
def tasks_admin_new() -> SitePage:
    return new_project_page(manage.build_new_form())


@pages.post("/tasks/admin/new")
def tasks_admin_create(form: Annotated[NewProject, Form()], user: ProjectManagerDep, client_ip: ClientIpDep) -> Response:
    """Set up a project. A list someone named is read and frozen here; a picker's is picked afterwards, off the request."""
    values = form.model_dump()
    definition, resolved, error = manage.parse_create(values)
    if error:
        # Shown on the form as it was posted: a pasted list is too much to lose to a redirect.
        return new_project_page(manage.build_new_form(values, error), status.HTTP_400_BAD_REQUEST)
    with web_ctx_ip(client_ip):
        initiative = initiatives.create(site.get(), definition, resolved.picks if resolved else None, user.key)
    return back_to_project(initiative.slug, "note", _("The project is set up. Check its books below."))


@pages.get("/tasks/admin/{slug}")
def tasks_admin_project(slug: str) -> SitePage:
    """One community project: its definition, its progress by detail, and its saves."""
    detail = manage.build_detail(find_project(slug))
    body = render_jinja_template("contribute/admin/project.html.jinja", page=detail)
    return SitePage(body, page=admin_page(detail["project"]["title"]))


Rev = Annotated[str, Form(description="The definition's revision when the page was rendered; a stale one is refused.")]


@pages.post("/tasks/admin/{slug}/hide")
def tasks_admin_hide(slug: str, user: ProjectManagerDep, client_ip: ClientIpDep, rev: Rev = "") -> RedirectResponse:
    find_project(slug)
    return change_project(slug, user, client_ip, rev, "hide", {"hidden": True}, _("The project is hidden from the Tasks and stats pages."))


@pages.post("/tasks/admin/{slug}/unhide")
def tasks_admin_unhide(slug: str, user: ProjectManagerDep, client_ip: ClientIpDep, rev: Rev = "") -> RedirectResponse:
    find_project(slug)
    return change_project(slug, user, client_ip, rev, "unhide", {"hidden": False}, _("The project is visible again."))


@pages.post("/tasks/admin/{slug}/stop")
def tasks_admin_stop(slug: str, user: ProjectManagerDep, client_ip: ClientIpDep, rev: Rev = "") -> RedirectResponse:
    if find_project(slug).status() != "live":
        return back_to_project(slug, "error", _("Only a live project can be stopped."))
    ends_at = datetime.now(UTC).isoformat(timespec="seconds")
    return change_project(slug, user, client_ip, rev, "stop", {"ends_at": ends_at}, _("The project has ended. It hands out no more tasks."))


@pages.post("/tasks/admin/{slug}/headline")
def tasks_admin_headline(slug: str, user: ProjectManagerDep, client_ip: ClientIpDep, rev: Rev = "") -> RedirectResponse:
    initiative = find_project(slug)
    if initiative.status() != "live" or initiative.hidden:
        return back_to_project(slug, "error", _("Only a live project that isn't hidden can be featured."))
    return change_project(slug, user, client_ip, rev, "headline", {}, _("This is now the featured project."))


@pages.post("/tasks/admin/{slug}/edit")
def tasks_admin_edit(
    slug: str,
    user: ProjectManagerDep,
    client_ip: ClientIpDep,
    rev: Rev = "",
    title: Annotated[str, Form()] = "",
    description: Annotated[str, Form()] = "",
    starts: Annotated[str, Form()] = "",
    ends: Annotated[str, Form()] = "",
    goal: Annotated[str, Form()] = "",
) -> RedirectResponse:
    initiative = find_project(slug)
    changes, error = manage.parse_edit(initiative, title, description, starts, ends, goal)
    if not error and changes.get("starts_at") and not initiative.pick and not initiatives.load_frozen(initiative, site.get()):
        error = _("A project needs books before it can start.")
    if error:
        return back_to_project(slug, "error", error)
    if not changes:
        return back_to_project(slug, "note", _("Nothing changed."))
    return change_project(slug, user, client_ip, rev, "edit", changes, _("Saved."))


@pages.post("/tasks/admin/{slug}/delete")
def tasks_admin_delete(slug: str, user: ProjectManagerDep, client_ip: ClientIpDep) -> RedirectResponse:
    initiative = find_project(slug)
    if initiatives.is_builtin(initiative) or initiative.status() not in ("draft", "scheduled"):
        return back_to_project(slug, "error", _("Only a project that hasn't started can be deleted. Stop or hide this one."))
    with web_ctx_ip(client_ip):
        initiatives.delete(site.get(), initiative)
    response = RedirectResponse(manage.BASE_URL, status_code=status.HTTP_303_SEE_OTHER)
    set_flash_cookie(response, "note", _("The project is deleted."))
    return response
