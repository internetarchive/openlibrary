"""/stats/merges: per-librarian counts of closed community edit requests, for librarians and above."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Annotated, ClassVar, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ValidationInfo, field_validator

from openlibrary.core.edits import STATS_RANGES, STATS_SORT_COLUMNS, CommunityEditsQueue, MergeStatsRow, StatsRole, StatsSort
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.dependencies import PositiveIntParam, changequery
from openlibrary.fastapi.shared.site_page import LoggedInUserDep, SitePage, SitePageRoute
from openlibrary.i18n import gettext as _

if TYPE_CHECKING:
    from openlibrary.core.shell.user import ShellUser


class MergeStatsForm(BaseModel):
    group: Literal["reviewers", "submitters"] = "reviewers"
    range: Literal["all", "year", "month"] = "all"
    sort: StatsSort = "total"
    order: Literal["asc", "desc"] = "desc"
    page: PositiveIntParam = 1

    GROUPS: ClassVar[dict[str, StatsRole]] = {"reviewers": "reviewer", "submitters": "submitter"}

    @field_validator("group", "range", "sort", "order", mode="before")
    @classmethod
    def valid_choice(cls, value: str, info: ValidationInfo) -> str:
        assert info.field_name is not None
        choices = {"group": cls.GROUPS, "range": STATS_RANGES, "sort": STATS_SORT_COLUMNS, "order": ("asc", "desc")}
        if value not in choices[info.field_name]:
            suffix = 'Must be "asc" or "desc".' if info.field_name == "order" else f"Must be one of {list(choices[info.field_name])}."
            raise HTTPException(400, detail=f'Invalid {info.field_name} parameter: "{value}". {suffix}')
        return value


@dataclass(frozen=True)
class MergeStatsNav:
    reviewers: str
    submitters: str
    ranges: Mapping[str, str]
    sorts: Mapping[str, str]

    @classmethod
    def from_request(cls, request: Request) -> MergeStatsNav:
        link = partial(changequery, request)
        order = "asc" if request.query_params.get("order", "desc") == "desc" else "desc"
        selected = request.query_params.get("sort", "total")
        return cls(
            reviewers=link(group="reviewers", page=None),
            submitters=link(group="submitters", page=None),
            ranges={key: link(range=key, page=None) for key in STATS_RANGES},
            sorts={key: link(sort=key, order=order if key == selected else "desc", page=None) for key in STATS_SORT_COLUMNS},
        )


MergeStatsNavDep = Annotated[MergeStatsNav, Depends(MergeStatsNav.from_request)]


def require_librarian(user: LoggedInUserDep) -> ShellUser:
    """Librarians, super-librarians and admins: everyone who submits or reviews merge requests.

    A visitor is sent to log in and back; a member without the role gets a 403.
    """
    if not user.is_librarian:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only librarians can see merge request statistics")
    return user


# On the router, so a page added here can't be left ungated.
pages = APIRouter(route_class=SitePageRoute, dependencies=[Depends(require_librarian)])
PAGE_SIZE = 25


@dataclass(frozen=True)
class MergeStatsData:
    rows: list[MergeStatsRow]
    total_pages: int

    @classmethod
    async def read(cls, form: MergeStatsForm) -> MergeStatsData:
        days = STATS_RANGES[form.range]
        since = dt.date.today() - dt.timedelta(days=days) if days else None
        role = form.GROUPS[form.group]
        rows = await CommunityEditsQueue.get_stats(role, since=since, sort=form.sort, order=form.order, limit=PAGE_SIZE, page=form.page)
        total = await CommunityEditsQueue.get_stats_count(role, since=since)
        return cls(rows=rows, total_pages=(total + PAGE_SIZE - 1) // PAGE_SIZE)


@pages.get("/stats/merges")
async def merge_stats(form: Annotated[MergeStatsForm, Query()], nav: MergeStatsNavDep) -> SitePage:
    body = render_jinja_template("merge_request_table/merge_request_stats.html.jinja", form=form, nav=nav, data=await MergeStatsData.read(form))
    return SitePage(body, page=PageMeta(title=_("Community Edit Request Statistics")))
