"""
FastAPI endpoints for borrowing books.

The shared outcome logic lives in handle_borrow_async(); these routes translate
its result into redirects, flash cookies, 404s, or the interstitial page.
"""

from __future__ import annotations

import logging
from typing import Annotated

import httpx2
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from openlibrary.config import LOGIN_COOKIE_NAME
from openlibrary.core import app_metrics
from openlibrary.fastapi.shared.site_page import SitePage, SitePageRoute
from openlibrary.fastapi.shared.utils import set_flash_cookie
from openlibrary.plugins.upstream.borrow import (
    BorrowNotFound,
    BorrowParams,
    BorrowRedirect,
    handle_borrow_async,
    ia_unavailable_message,
)
from openlibrary.utils.request_context import site

logger = logging.getLogger("openlibrary.fastapi.borrow")

router = APIRouter()
# Routes that can return the interstitial page, which needs the site shell and its JS bundle.
pages = APIRouter(route_class=SitePageRoute)


async def _borrow_params_from_request(request: Request) -> BorrowParams:
    """FastAPI dependency: builds BorrowParams from query params merged with
    the POST form body (body wins), matching web.input() semantics. Forms
    like ReturnForm post action/redirect in the body, not the query string."""
    data = dict(request.query_params)
    if request.method == "POST":
        form = await request.form()
        data.update({k: v for k, v in form.multi_items() if isinstance(v, str)})
    return BorrowParams.model_validate(data)


def _resolve_ocaid_to_olid(ocaid: str) -> str | None:
    """Resolves an IA identifier to its canonical OL edition OLID, or None
    if there's no such edition."""
    ia_edition = site.get().get(f"/books/ia:{ocaid}")
    # An IA item with no OL edition comes back as a placeholder /type/edition, not a redirect, so it has no location.
    if not ia_edition or not ia_edition.location:
        return None
    if not (edition := site.get().get(ia_edition.location)):
        return None
    return edition.key.removeprefix("/books/")


@pages.get("/books/{olid}/{slug}/borrow")
@pages.post("/books/{olid}/{slug}/borrow")
async def borrow(
    request: Request,
    olid: str,
    slug: str,
    params: Annotated[BorrowParams, Depends(_borrow_params_from_request)],
) -> Response:
    """Called when the user wants to borrow the edition."""
    key = f"/books/{olid}"
    try:
        # is_post gates the state-changing actions off GET (CSRF,
        # GHSA-f6c7-fpxc-7r63); checkout_with_ocaid_post reaches here with a POST
        # request, so its forwarded borrows are POSTs too.
        result = await handle_borrow_async(
            key,
            params,
            s3_cookie=request.cookies.get("s3"),
            is_post=request.method == "POST",
        )
    except httpx2.HTTPError:
        logger.exception("archive.org lending call failed during %s of %s", params.action, key)
        app_metrics.lending_ia_error(params.action)
        result = BorrowRedirect(key, flash=("error", ia_unavailable_message()))

    match result:
        case BorrowNotFound():
            raise HTTPException(status_code=404)
        case BorrowRedirect():
            response = RedirectResponse(
                url=result.url,
                status_code=301 if result.permanent else 303,
            )
            if result.clear_login_cookie:
                response.delete_cookie(LOGIN_COOKIE_NAME)
            if result.flash:
                set_flash_cookie(response, *result.flash)
            return response
        case _:
            # The interstitial, in the site shell as on web.py; its countdown is interstitial.js in the bundle.
            return SitePage(str(result))


@router.get("/borrow/ia/{ocaid}")
async def checkout_with_ocaid_get(ocaid: str, request: Request) -> Response:
    """Redirect shim: translates an IA identifier into the canonical OL
    /borrow URL. Unlike POST below, this is browser-navigable, so it should
    land on (and become bookmarkable at) the canonical URL rather than
    staying on this one.
    """
    olid = _resolve_ocaid_to_olid(ocaid)
    if olid is None:
        raise HTTPException(status_code=404)
    url = f"/books/{olid}/x/borrow"
    query = str(request.query_params)
    if query:
        url += f"?{query}"
    return RedirectResponse(url=url, status_code=303)


@pages.post("/borrow/ia/{ocaid}")
async def checkout_with_ocaid_post(ocaid: str, request: Request) -> Response:
    """Forwards a borrow request to the canonical /borrow route above in-process
    rather than redirecting -- a POST isn't bookmarked, so there's nothing to
    gain by round-tripping through the browser first.
    """
    olid = _resolve_ocaid_to_olid(ocaid)
    if olid is None:
        raise HTTPException(status_code=404)
    return await borrow(request, olid=olid, slug="x", params=await _borrow_params_from_request(request))
