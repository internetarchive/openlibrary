"""`/merges`: the community edit request queue for logged-in patrons."""

from __future__ import annotations

from typing import Annotated, Any, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationInfo, field_validator

from openlibrary.core.edits import ApiMode, CommunityEditsQueue
from openlibrary.core.jinja import render_jinja_template
from openlibrary.fastapi.shared.dependencies import get_fullpath
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.plugins.upstream.edits import process_merge_request

PAGE_SIZE = 25


class MergeRequestForm(BaseModel):
    page: int = 1
    limit: int = PAGE_SIZE
    mode: ApiMode = "open"
    submitter: str | None = None
    reviewer: str | None = None
    order: Literal["asc", "desc"] = "desc"
    status: str | None = None

    @field_validator("page", "limit", mode="before")
    @classmethod
    def positive_number(cls, value: str | int, info: ValidationInfo) -> int:
        try:
            return max(int(value), 1)
        except ValueError, TypeError:
            raise HTTPException(400, detail=f'Invalid {info.field_name} parameter: "{value}". Must be a number.') from None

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


def require_login(user: CurrentUserDep, fullpath: Annotated[str, Depends(get_fullpath)]) -> Any:
    """Send a visitor to log in and back, as web.py's ``require_login`` did."""
    if user is None:
        raise HTTPException(
            status.HTTP_303_SEE_OTHER,
            headers={"Location": "/account/login?" + urlencode({"redirect": fullpath})},
        )
    return user


LoginUserDep = Annotated[Any, Depends(require_login)]


class ChangeQuery:
    """Build links that keep the current query and change only the given keys."""

    def __init__(self, request: Request) -> None:
        self.path = request.url.path
        self.params: dict[str, list[str]] = {}
        for key, value in request.query_params.multi_items():
            self.params.setdefault(key, []).append(value)

    def __call__(self, **changes: str | None) -> str:
        params = dict(self.params)
        for key, value in changes.items():
            if value is None:
                params.pop(key, None)
            else:
                params[key] = [value]
        encoded = urlencode(params, doseq=True)
        return self.path + (f"?{encoded}" if encoded else "")


pages = APIRouter(route_class=SitePageRoute, dependencies=[Depends(require_login)])


@pages.get("/merges")
def merges(request: Request, user: LoginUserDep, form: Annotated[MergeRequestForm, Query()]) -> SitePage:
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
        "submitters": CommunityEditsQueue.get_submitters(),
        "reviewers": CommunityEditsQueue.get_reviewers(),
    }

    librarians = {
        "submitters": total_found["submitters"],
        "reviewers": total_found["reviewers"],
    }

    total_for_mode = total_found.get(form.mode, total_found["open"] + total_found["closed"])
    total_pages = max(1, -(-total_for_mode // PAGE_SIZE))
    body = render_jinja_template(
        "merge_request_table/merge_request_table.html.jinja",
        total=total_found,
        librarians=librarians,
        merge_requests=merge_requests,
        user=user,
        form=form,
        changequery=ChangeQuery(request),
        total_pages=total_pages,
    )
    return SitePage(body)


@pages.post("/merges")
def merges_post(request: Request, user: LoginUserDep, body: dict) -> JSONResponse:
    if not user.is_librarian:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED)

    rtype = body.pop("rtype", "")
    return JSONResponse(process_merge_request(rtype, body))
