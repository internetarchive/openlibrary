"""`/merges`: the community edit request queue for logged-in patrons."""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil
from typing import Annotated, ClassVar, Literal, Self

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field, model_validator

from openlibrary.core.edits import ApiMode, CommunityEditsQueue, get_status_for_view
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.auth import LibrarianDep, LoginOrRedirectDep  # noqa: TC001
from openlibrary.fastapi.shared.site_page import SitePage, SitePageRoute
from openlibrary.fastapi.shared.utils import PageQuery
from openlibrary.i18n import gettext as _
from openlibrary.plugins.upstream.edits import MergeRequestConflict, create_request, update_request

PAGE_SIZE = 25


class MergeRequestForm(PageQuery):
    PATH: ClassVar[str] = "/merges"

    page: Annotated[int, Field(ge=1)] = 1
    limit: Annotated[int, Field(ge=1)] = PAGE_SIZE
    mode: ApiMode = "open"
    submitter: str | None = None
    reviewer: str | None = None
    order: Literal["asc", "desc"] = "desc"
    status: str | None = None


@dataclass(frozen=True)
class Toggle:
    """A filter link: ``href`` turns the filter on, or off when it is already ``checked``."""

    href: str
    checked: bool


@dataclass(frozen=True)
class MergesNav:
    modes: dict[str, str]
    statuses: dict[str, Toggle]
    sorts: dict[str, Toggle]
    submitted_by_me: Toggle
    assigned_to_nobody: Toggle
    submitters: dict[str, Toggle]
    reviewers: dict[str, Toggle]

    @classmethod
    def build(cls, form: MergeRequestForm, username: str, submitters: list[str], reviewers: list[str]) -> MergesNav:
        def toggle(key: str, value: str, current: str | None) -> Toggle:
            checked = current == value
            return Toggle(form.href(page=1, **{key: None if checked else value}), checked)

        return cls(
            modes={mode: form.href(page=1, mode=mode, status=None) for mode in ("open", "closed")},
            statuses={status: toggle("status", status, form.status) for status in ("2", "0")},
            sorts={order: toggle("order", order, form.order) for order in ("desc", "asc")},
            submitted_by_me=toggle("submitter", username, form.submitter),
            # "Assigned to nobody" clears any reviewer filter rather than switching to it.
            assigned_to_nobody=Toggle(form.href(page=1, reviewer="None" if form.reviewer is None else None), form.reviewer == "None"),
            submitters={name: toggle("submitter", name, form.submitter) for name in submitters},
            reviewers={name: toggle("reviewer", name, form.reviewer) for name in reviewers},
        )


pages = APIRouter(route_class=SitePageRoute)
router = APIRouter(tags=["merges"])


@pages.get("/merges")
def merges(user: LoginOrRedirectDep, form: Annotated[MergeRequestForm, Query()]) -> SitePage:
    merge_requests = CommunityEditsQueue.get_requests(
        page=form.page,
        limit=form.limit,
        mode=form.mode,
        submitter=form.submitter,
        reviewer=form.reviewer,
        order_by_updated=form.order,
        status=form.status,
    ).list()

    total_found = {
        "open": CommunityEditsQueue.get_counts_by_mode(mode="open", submitter=form.submitter, reviewer=form.reviewer),
        "closed": CommunityEditsQueue.get_counts_by_mode(mode="closed", submitter=form.submitter, reviewer=form.reviewer),
    }
    nav = MergesNav.build(
        form,
        username=user.key.split("/")[-1],
        submitters=[s.get("submitter", "default submitter") for s in CommunityEditsQueue.get_submitters()],
        reviewers=[r.get("reviewer", "default reviewer") for r in CommunityEditsQueue.get_reviewers()],
    )

    total_for_mode = total_found.get(form.mode, total_found["open"] + total_found["closed"])
    body = render_jinja_template(
        "merge_request_table/merge_request_table.html.jinja",
        total=total_found,
        merge_requests=merge_requests,
        user=user,
        form=form,
        nav=nav,
        total_pages=ceil(total_for_mode / PAGE_SIZE),
    )
    return SitePage(body, page=PageMeta(title=_("Community Edit Requests")))


class CreateMergeRequest(BaseModel):
    rtype: Literal["create-request"]
    action: Literal["create-pending", "create-merged"]
    mr_type: Literal[1, 2]  # CommunityEditsQueue.TYPE: work merge, author merge
    olids: str
    comment: str | None = None
    primary: str | None = None


class UpdateMergeRequest(BaseModel):
    rtype: Literal["update-request"]
    action: Literal["comment", "claim", "unassign", "approve", "decline"]
    mrid: int
    comment: str | None = None

    @model_validator(mode="after")
    def comment_has_text(self) -> Self:
        if self.action == "comment" and not self.comment:
            raise ValueError("A comment needs text")
        return self


MergeRequestBody = Annotated[CreateMergeRequest | UpdateMergeRequest, Field(discriminator="rtype")]


class MergeRequestResponse(BaseModel):
    status: Literal["ok"] = "ok"
    id: int | None = Field(default=None, description="The new request's id, after a create")
    reviewer: str | None = Field(default=None, description="The new reviewer, after a claim")
    new_status: str | None = Field(default=None, serialization_alias="newStatus", description="The request's status label, after a claim or unassign")


@router.post("/merges", responses={409: {"description": "The queue refused the change, e.g. the request already exists or is closed"}})
def merges_post(user: LibrarianDep, body: MergeRequestBody) -> MergeRequestResponse:
    try:
        match body:
            case CreateMergeRequest():
                return MergeRequestResponse(id=create_request(user.username, body.action, body.mr_type, body.olids, body.comment, body.primary))
            case UpdateMergeRequest():
                update_request(user.username, body.action, body.mrid, body.comment)
    except MergeRequestConflict as e:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(e)) from e

    pending = get_status_for_view(CommunityEditsQueue.STATUS["PENDING"])
    match body.action:
        case "claim":
            return MergeRequestResponse(reviewer=user.username, new_status=pending)
        case "unassign":
            return MergeRequestResponse(new_status=pending)
        case _:
            return MergeRequestResponse()
