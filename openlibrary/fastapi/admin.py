"""FastAPI routes for admin page actions whose pages still render through web.py."""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse

from openlibrary import accounts
from openlibrary.fastapi.auth import AdminDep  # noqa: TC001
from openlibrary.fastapi.shared.dependencies import ClientIpDep  # noqa: TC001
from openlibrary.fastapi.shared.utils import FlashType, set_flash_cookie
from openlibrary.plugins.admin.code import revert_all_user_edits
from openlibrary.plugins.upstream.forms import email_not_already_used, vemail, vpass
from openlibrary.utils.request_context import web_ctx_ip

logger = logging.getLogger("openlibrary.fastapi.admin")

router = APIRouter()


def _redirect(request: Request, flash_type: FlashType | None = None, message: str = "") -> Response:
    response = Response(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": request.url.path})
    if flash_type:
        set_flash_cookie(response, flash_type, message)
    return response


@router.post("/admin/people/{username}")
def people_view_post(
    username: str,
    request: Request,
    _: AdminDep,
    client_ip: ClientIpDep,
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

    # Infobase logs every write with the thread-local web.ctx.ip, which FastAPI never sets.
    with web_ctx_ip(client_ip):
        if action == "update_email":
            if not vemail.valid(email):
                return _redirect(request, "error", vemail.msg)
            if not email_not_already_used.valid(email):
                return _redirect(request, "error", email_not_already_used.msg)
            account.update_email(email)
            return _redirect(request, "info", "Email updated successfully!")

        if action == "update_password":
            if not vpass.valid(password):
                return _redirect(request, "error", vpass.msg)
            account.update_password(password)
            logger.info("updated password of %s", account.get_user().key)
            return _redirect(request, "info", "Password updated successfully!")

        if action == "activate_account":
            account.activate()
            return _redirect(request)

        if action == "block_account":
            account.block()
            return _redirect(request)

        if action == "block_account_and_revert":
            account.block()
            edit_count, deleted_count = revert_all_user_edits(account)
            return _redirect(request, "info", f"Blocked the account and reverted all {edit_count} edits. {deleted_count} records deleted.")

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
            message = (
                f"Account anonymized. New username: {results['new_username']}. "
                f"Notes deleted: {results['booknotes_count']}. "
                f"Ratings updated: {results['ratings_count']}. "
                f"Observations updated: {results['observations_count']}. "
                f"Bookshelves updated: {results['bookshelves_count']}. "
                f"Merge requests updated: {results['merge_request_count']}"
            )
            return _redirect(request, "info", message)

        return _redirect(request)
