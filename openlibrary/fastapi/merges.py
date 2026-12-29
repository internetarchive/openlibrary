"""`/merges`: the community edit request queue for logged-in patrons."""

from __future__ import annotations

from functools import partial
from math import ceil
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, field_validator

from openlibrary.core.edits import ApiMode, CommunityEditsQueue
from openlibrary.core.jinja import render_jinja_template
from openlibrary.fastapi.shared.dependencies import PositiveIntParam, changequery
from openlibrary.fastapi.shared.site_page import LoggedInUserDep, SitePage, SitePageRoute, require_login
from openlibrary.plugins.upstream.edits import process_merge_request

PAGE_SIZE = 25


class MergeRequestForm(BaseModel):
    page: PositiveIntParam = 1
    limit: PositiveIntParam = PAGE_SIZE
    mode: ApiMode = "open"
    submitter: str | None = None
    reviewer: str | None = None
    order: Literal["asc", "desc"] = "desc"
    status: str | None = None

    @field_validator("mode", mode="before")
    @classmethod
    def valid_mode(cls, value: str) -> str:
        if value and value.lower() in CommunityEditsQueue.MODES:
            return value.lower()
        raise HTTPException(400, detail=f'Invalid mode parameter: "{value}". Must be one of {list(CommunityEditsQueue.MODES.keys())}.')

    @field_validator("order", mode="before")
    @classmethod
    def valid_order(cls, value: str) -> str:
        if value and value.lower() in ("asc", "desc"):
            return value.lower()
        raise HTTPException(400, detail=f'Invalid order parameter: "{value}". Must be "asc" or "desc".')


pages = APIRouter(route_class=SitePageRoute, dependencies=[Depends(require_login)])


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


@pages.post("/merges")
def merges_post(user: LoggedInUserDep, body: dict) -> JSONResponse:
    if not user.is_librarian:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED)

    rtype = body.pop("rtype", "")
    return JSONResponse(process_merge_request(rtype, body))
