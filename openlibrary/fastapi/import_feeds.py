"""/import/feeds: the admin page listing the feeds BookWorm harvests (``feed_registry``)."""

from __future__ import annotations

import functools
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, HTTPException, status

from openlibrary.accounts import get_current_user
from openlibrary.bookworm import registry_admin
from openlibrary.core.helpers import commify, datestr
from openlibrary.core.imports import IMPORT_ITEM_STATUSES
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.i18n import gettext as _
from openlibrary.utils.request_context import get_request_lang

if TYPE_CHECKING:
    from openlibrary.core.shell.user import ShellUser

BASE_URL = "/import/feeds"


# Plain def: the usergroup lookup blocks on infobase.
def require_admin(user: CurrentUserDep) -> ShellUser:
    """Admins only, visitors included in the 403, as /import/batch has it."""
    # The shell's user has no admin flag, so this is a second lookup.
    if user is None or not (full_user := get_current_user()) or not full_user.is_admin():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission Denied.")
    return user


# On the router, so a page added here can't be left ungated.
pages = APIRouter(route_class=SitePageRoute, dependencies=[Depends(require_admin)])


@pages.get(BASE_URL)
async def import_feeds() -> SitePage:
    """Every registered feed, with the progress of the batch it harvests into."""
    feeds = await registry_admin.list_feeds()
    body = render_jinja_template(
        "import_feeds/index.html.jinja",
        nav={"path": BASE_URL, "is_admin": True},
        feeds=feeds,
        batches=await registry_admin.find_batches(feeds),
        statuses=IMPORT_ITEM_STATUSES,
        commify=functools.partial(commify, lang=get_request_lang()),
        datestr=datestr,
    )
    return SitePage(body, page=PageMeta(title=_("Import Feeds"), cssfile="admin", robots="noindex"))
