"""/import/feeds: the admin pages listing, adding, editing and removing the feeds BookWorm harvests (``feed_registry``)."""

from __future__ import annotations

import functools
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, status
from fastapi.responses import RedirectResponse

from openlibrary.accounts import get_current_user
from openlibrary.bookworm import registry_admin
from openlibrary.bookworm.registry_admin import FeedForm
from openlibrary.core.helpers import commify, datestr
from openlibrary.core.imports import IMPORT_ITEM_STATUSES
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.fastapi.shared.utils import set_flash_cookie
from openlibrary.i18n import gettext as _
from openlibrary.utils.request_context import get_request_lang

if TYPE_CHECKING:
    from openlibrary.bookworm.registry import FeedRegistry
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


def feeds_page(template: str, title: str, path: str, status_code: int = status.HTTP_200_OK, **values) -> SitePage:
    body = render_jinja_template(
        template,
        nav={"path": path, "is_admin": True},
        forms={
            "feed_types": registry_admin.FEED_TYPES,
            "statuses": registry_admin.STATUSES,
            "id_strategies": registry_admin.ID_STRATEGIES,
            "cursor_styles": registry_admin.CURSOR_STYLES,
        },
        **values,
    )
    return SitePage(body, page=PageMeta(title=title, cssfile="admin", robots="noindex"), status_code=status_code)


def back_to_list(message: str) -> RedirectResponse:
    response = RedirectResponse(BASE_URL, status_code=status.HTTP_303_SEE_OTHER)
    set_flash_cookie(response, "success", message)
    return response


async def find_feed(feed_id: int) -> FeedRegistry:
    if not (feed := await registry_admin.get_feed(feed_id)):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such feed")
    return feed


@pages.get(BASE_URL)
async def import_feeds() -> SitePage:
    """Every registered feed, with the progress of the batch it harvests into."""
    feeds = await registry_admin.list_feeds()
    return feeds_page(
        "import_feeds/index.html.jinja",
        _("Import Feeds"),
        BASE_URL,
        feeds=feeds,
        batches=await registry_admin.find_batches(feeds),
        statuses=IMPORT_ITEM_STATUSES,
        commify=functools.partial(commify, lang=get_request_lang()),
        datestr=datestr,
    )


# Declared before the {feed_id} routes so "new" reads as the page, not a bad id.
@pages.get(f"{BASE_URL}/new")
async def import_feeds_new() -> SitePage:
    return feeds_page("import_feeds/edit.html.jinja", _("New Feed"), BASE_URL, feed=None, form=FeedForm.model_construct(provider_name="", url=""))


@pages.post(f"{BASE_URL}/new")
async def import_feeds_create(form: Annotated[FeedForm, Form()]):
    if await registry_admin.create_feed(form) is None:
        error = _("A feed with this provider and URL already exists.")
        return feeds_page("import_feeds/edit.html.jinja", _("New Feed"), BASE_URL, status.HTTP_400_BAD_REQUEST, feed=None, form=form, error=error)
    return back_to_list(_("Added the feed."))


@pages.get(f"{BASE_URL}/{{feed_id}}")
async def import_feeds_edit(feed_id: int) -> SitePage:
    feed = await find_feed(feed_id)
    return feeds_page("import_feeds/edit.html.jinja", _("Edit Feed"), BASE_URL, feed=feed, form=FeedForm.from_feed(feed))


@pages.post(f"{BASE_URL}/{{feed_id}}")
async def import_feeds_update(feed_id: int, form: Annotated[FeedForm, Form()]):
    feed = await find_feed(feed_id)
    if not await registry_admin.update_feed(feed_id, form):
        error = _("A feed with this provider and URL already exists.")
        return feeds_page("import_feeds/edit.html.jinja", _("Edit Feed"), BASE_URL, status.HTTP_400_BAD_REQUEST, feed=feed, form=form, error=error)
    return back_to_list(_("Saved the feed."))


@pages.post(f"{BASE_URL}/{{feed_id}}/delete")
async def import_feeds_delete(feed_id: int) -> RedirectResponse:
    await find_feed(feed_id)
    await registry_admin.delete_feed(feed_id)
    return back_to_list(_("Deleted the feed."))
