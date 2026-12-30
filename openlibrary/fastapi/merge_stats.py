"""/stats/merges: per-librarian counts of closed community edit requests, for librarians and above."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, ClassVar, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import Field

from openlibrary.core.edits import STATS_RANGES, STATS_SORT_COLUMNS, CommunityEditsQueue, MergeStatsRow, StatsRole, StatsSort
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.auth import LoginOrRedirectDep  # noqa: TC001
from openlibrary.fastapi.shared.site_page import SitePage, SitePageRoute
from openlibrary.fastapi.shared.utils import PageQuery
from openlibrary.i18n import gettext as _

if TYPE_CHECKING:
    from openlibrary.core.shell.user import ShellUser


class MergeStatsForm(PageQuery):
    PATH: ClassVar[str] = "/stats/merges"

    group: Literal["reviewers", "submitters"] = "reviewers"
    range: Literal["all", "year", "month"] = "all"
    sort: StatsSort = "total"
    order: Literal["asc", "desc"] = "desc"
    page: Annotated[int, Field(ge=1)] = 1

    GROUPS: ClassVar[dict[str, StatsRole]] = {"reviewers": "reviewer", "submitters": "submitter"}


@dataclass(frozen=True)
class MergeStatsNav:
    reviewers: str
    submitters: str
    ranges: Mapping[str, str]
    sorts: Mapping[str, str]

    @classmethod
    def from_form(cls, form: MergeStatsForm) -> MergeStatsNav:
        flipped = "asc" if form.order == "desc" else "desc"
        return cls(
            reviewers=form.href(group="reviewers", page=1),
            submitters=form.href(group="submitters", page=1),
            ranges={key: form.href(range=key, page=1) for key in STATS_RANGES},
            sorts={key: form.href(sort=key, order=flipped if key == form.sort else "desc", page=1) for key in STATS_SORT_COLUMNS},
        )


def require_librarian_or_redirect(user: LoginOrRedirectDep) -> ShellUser:
    """Librarians, super-librarians and admins: everyone who submits or reviews merge requests.

    A visitor is sent to log in and back; a member without the role gets a 403.
    """
    if not user.is_librarian:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only librarians can see merge request statistics")
    return user


# On the router, so a page added here can't be left ungated.
pages = APIRouter(route_class=SitePageRoute, dependencies=[Depends(require_librarian_or_redirect)])
PAGE_SIZE = 25


@dataclass(frozen=True)
class MergeStatsData:
    rows: list[MergeStatsRow]
    total_pages: int

    @classmethod
    async def read(cls, form: MergeStatsForm) -> MergeStatsData:
        days = STATS_RANGES[form.range]
        since = dt.datetime.now(dt.UTC).date() - dt.timedelta(days=days) if days else None
        role = form.GROUPS[form.group]
        rows = await CommunityEditsQueue.get_stats(role, since=since, sort=form.sort, order=form.order, limit=PAGE_SIZE, page=form.page)
        total = await CommunityEditsQueue.get_stats_count(role, since=since)
        return cls(rows=rows, total_pages=(total + PAGE_SIZE - 1) // PAGE_SIZE)


@pages.get("/stats/merges")
async def merge_stats(form: Annotated[MergeStatsForm, Query()]) -> SitePage:
    body = render_jinja_template(
        "merge_request_table/merge_request_stats.html.jinja", form=form, nav=MergeStatsNav.from_form(form), data=await MergeStatsData.read(form)
    )
    return SitePage(body, page=PageMeta(title=_("Community Edit Request Statistics")))
