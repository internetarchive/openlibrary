"""/import/feeds: the admin page listing the feeds BookWorm harvests (``feed_registry``), and its row actions."""

from __future__ import annotations

import datetime as dt
import functools
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import RedirectResponse

from openlibrary.accounts import get_current_user
from openlibrary.bookworm import registry_admin
from openlibrary.core.helpers import commify, datestr
from openlibrary.core.imports import IMPORT_ITEM_STATUSES
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.fastapi.shared.utils import set_flash_cookie
from openlibrary.i18n import gettext as _
from openlibrary.i18n import ungettext
from openlibrary.utils.request_context import get_request_lang

if TYPE_CHECKING:
    from openlibrary.core.shell.user import ShellUser

BASE_URL = "/import/feeds"

# Mirrors olsystem's etc/cron.d/openlibrary.ol_home0 line `17 */6 * * *` (UTC): change both together.
HARVEST_EVERY = dt.timedelta(hours=6)
HARVEST_AT_MINUTE = 17


def harvest_ticks(now: dt.datetime) -> tuple[dt.datetime, dt.datetime]:
    """The scheduled harvest at or before ``now``, and the one after it (naive UTC)."""
    first_today = now.replace(hour=0, minute=HARVEST_AT_MINUTE, second=0, microsecond=0)
    # Floor division of a negative timedelta rounds down, so before 00:17 this lands on yesterday's last tick.
    last = first_today + HARVEST_EVERY * ((now - first_today) // HARVEST_EVERY)
    return last, last + HARVEST_EVERY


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
    now = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    last_harvest, next_harvest = harvest_ticks(now)
    body = render_jinja_template(
        "import_feeds/index.html.jinja",
        nav={"path": BASE_URL, "is_admin": True},
        feeds=feeds,
        batches=await registry_admin.find_batches(feeds),
        statuses=IMPORT_ITEM_STATUSES,
        commify=functools.partial(commify, lang=get_request_lang()),
        datestr=datestr,
        schedule={"last": last_harvest, "next": next_harvest, "now": now},
    )
    return SitePage(body, page=PageMeta(title=_("Import Feeds"), cssfile="admin", robots="noindex"))


@pages.post(f"{BASE_URL}/{{feed_id}}/reimport")
async def import_feeds_reimport(feed_id: int) -> RedirectResponse:
    """Clear the feed's batch and cursor so its next harvest re-imports everything."""
    if not (feed := await registry_admin.get_feed(feed_id)):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such feed")
    cleared = await registry_admin.reset_feed(feed)
    response = RedirectResponse(BASE_URL, status_code=status.HTTP_303_SEE_OTHER)
    message = ungettext(
        "Cleared %(count)s record. %(provider)s will be fully re-imported on its next harvest.",
        "Cleared %(count)s records. %(provider)s will be fully re-imported on its next harvest.",
        cleared,
        count=cleared,
        provider=feed.provider_name,
    )
    set_flash_cookie(response, "success", message)
    return response
