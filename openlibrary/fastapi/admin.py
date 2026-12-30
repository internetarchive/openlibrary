"""FastAPI routes for admin page actions whose pages still render through web.py."""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse

from openlibrary import accounts
from openlibrary.fastapi.auth import AdminDep  # noqa: TC001
from openlibrary.fastapi.shared.site_page import SitePageRoute
from openlibrary.fastapi.shared.utils import FlashType, set_flash_cookie
from openlibrary.i18n import gettext as _
from openlibrary.plugins.admin.code import revert_all_user_edits
from openlibrary.plugins.upstream.forms import email_not_already_used, vemail, vpass

logger = logging.getLogger("openlibrary.fastapi.admin")

router = APIRouter()
pages = APIRouter(route_class=SitePageRoute)


@pages.get("/admin")
async def admin_index() -> RedirectResponse:
    """Send everyone to the stats page, which is public, so there is no permission check."""
    return RedirectResponse("/stats", status_code=status.HTTP_303_SEE_OTHER)


def _redirect(request: Request, flash_type: FlashType | None = None, message: str = "") -> Response:
    response = Response(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": request.url.path})
    if flash_type:
        set_flash_cookie(response, flash_type, message)
    return response


@router.post("/admin/people/{username}")
def people_view_post(
    username: str,
    request: Request,
    _admin: AdminDep,
    action: Annotated[str | None, Form()] = None,
    email: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    tag: Annotated[str, Form()] = "",
    bot: Annotated[str, Form()] = "",
    dry_run: Annotated[str | None, Form()] = None,
) -> Response:
    """Run one of the account actions on the admin person page.

    The GET page is still web.py, so validation errors return to it with a
    flash banner instead of re-rendering its inline form errors.
    """
    account = accounts.find(username=username)
    if not account:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    if action == "update_email":
        if not vemail.valid(email):
            return _redirect(request, "error", vemail.msg)
        if not email_not_already_used.valid(email):
            return _redirect(request, "error", email_not_already_used.msg)
        account.update_email(email)
        return _redirect(request, "info", _("Email updated successfully!"))

    if action == "update_password":
        if not vpass.valid(password):
            return _redirect(request, "error", vpass.msg)
        account.update_password(password)
        logger.info("updated password of %s", account.get_user().key)
        return _redirect(request, "info", _("Password updated successfully!"))

    if action == "activate_account":
        account.activate()
        return _redirect(request)

    if action == "block_account":
        account.block()
        return _redirect(request)

    if action == "block_account_and_revert":
        account.block()
        edit_count, deleted_count = revert_all_user_edits(account)
        message = _("Blocked the account. Reverted %(edits)d edits and deleted %(deleted)d records.", edits=edit_count, deleted=deleted_count)
        return _redirect(request, "info", message)

    if action == "unblock_account":
        account.unblock()
        return _redirect(request)

    if action == "add_tag":
        account.add_tag(tag)
        return JSONResponse({"ok": "true"})

    if action == "remove_tag":
        account.remove_tag(tag)
        return JSONResponse({"ok": "true"})

    if action == "set_bot_flag":
        account.set_bot_flag(bool(bot) and bot.lower() == "true")
        return _redirect(request)

    if action == "su":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Temporarily disabled")

    if action == "anonymize_account":
        results = account.anonymize_sync(test=bool(dry_run))
        message = _(
            "Account anonymized. New username: %(new_username)s. "
            "Notes deleted: %(booknotes_count)s. "
            "Ratings updated: %(ratings_count)s. "
            "Observations updated: %(observations_count)s. "
            "Bookshelves updated: %(bookshelves_count)s. "
            "Merge requests updated: %(merge_request_count)s",
            **results,
        )
        return _redirect(request, "info", message)

    return _redirect(request)
