"""`/merges`: the community edit request queue for logged-in patrons."""

from __future__ import annotations

from functools import partial
from math import ceil
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from openlibrary.core.edits import ApiMode, CommunityEditsQueue
from openlibrary.core.jinja import render_jinja_template
from openlibrary.fastapi.auth import LibrarianDep, LoggedInUserDep  # noqa: TC001
from openlibrary.fastapi.shared.site_page import SitePage, SitePageRoute
from openlibrary.fastapi.shared.utils import changequery
from openlibrary.plugins.upstream.edits import create_request, update_request

PAGE_SIZE = 25


class MergeRequestForm(BaseModel):
    page: Annotated[int, Field(ge=1)] = 1
    limit: Annotated[int, Field(ge=1)] = PAGE_SIZE
    mode: ApiMode = "open"
    submitter: str | None = None
    reviewer: str | None = None
    order: Literal["asc", "desc"] = "desc"
    status: str | None = None


pages = APIRouter(route_class=SitePageRoute)


@pages.get("/merges")
def merges(request: Request, user: LoggedInUserDep, form: Annotated[MergeRequestForm, Query()]) -> SitePage:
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
    librarians = {"submitters": CommunityEditsQueue.get_submitters(), "reviewers": CommunityEditsQueue.get_reviewers()}

    total_for_mode = total_found.get(form.mode, total_found["open"] + total_found["closed"])
    body = render_jinja_template(
        "merge_request_table/merge_request_table.html.jinja",
        total=total_found,
        librarians=librarians,
        merge_requests=merge_requests,
        user=user,
        form=form,
        changequery=partial(changequery, request),
        total_pages=ceil(total_for_mode / PAGE_SIZE),
    )
    return SitePage(body)


class CreateMergeRequest(BaseModel):
    rtype: Literal["create-request"]
    action: Literal["create-pending", "create-merged"]
    mr_type: int
    olids: str
    comment: str | None = None
    primary: str | None = None


class UpdateMergeRequest(BaseModel):
    rtype: Literal["update-request"]
    action: Literal["comment", "claim", "unassign", "approve", "decline"]
    mrid: int
    comment: str | None = None


MergeRequestBody = Annotated[CreateMergeRequest | UpdateMergeRequest, Field(discriminator="rtype")]


@pages.post("/merges")
def merges_post(user: LibrarianDep, body: MergeRequestBody) -> dict:
    fields = body.model_dump(exclude={"rtype"})
    if isinstance(body, CreateMergeRequest):
        return create_request(user.username, **fields)
    return update_request(user.username, **fields)
