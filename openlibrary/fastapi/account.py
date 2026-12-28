"""
FastAPI account endpoints for authentication.
"""

from __future__ import annotations

import hashlib
import logging
import math
import time
from collections.abc import Generator
from contextlib import contextmanager
from math import ceil
from typing import TYPE_CHECKING, Annotated, Any, Final
from urllib.parse import unquote, urlencode, urlparse

import httpx2
import requests
import web
from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from infogami import config
from openlibrary import accounts
from openlibrary.accounts import InternetArchiveAccount, OLAuthenticationError, OpenLibraryAccount, RunAs, valid_email
from openlibrary.accounts.model import (
    audit_accounts,
    create_verification_cookie_value,
    encrypt_s3_keys,
    generate_login_code_for_user,
)
from openlibrary.config import LOGIN_COOKIE_NAME
from openlibrary.core import app_metrics, async_cache, ia, lending
from openlibrary.core.auth import ExpiredTokenError, HMACToken, MissingKeyError
from openlibrary.core.auth import TimedOneTimePassword as OTP
from openlibrary.core.env import get_ol_env
from openlibrary.core.follows import PubSub
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.lending import AccountNotFoundError
from openlibrary.core.shell.request import PageMeta
from openlibrary.fastapi.auth import (
    AuthenticatedUser,
    get_authenticated_user,
    require_authenticated_user,
)
from openlibrary.fastapi.shared.dependencies import ClientIpDep  # noqa: TC001
from openlibrary.fastapi.shared.nonblocking import nonblocking
from openlibrary.fastapi.shared.site_page import CurrentUserDep, SitePage, SitePageRoute
from openlibrary.fastapi.shared.utils import FlashType, set_flash_cookie, set_flash_cookies
from openlibrary.i18n import gettext as _
from openlibrary.plugins.openlibrary.pd import get_pd_options
from openlibrary.plugins.openlibrary.sentry import sentry
from openlibrary.plugins.recaptcha import recaptcha
from openlibrary.plugins.upstream import account as legacy_account
from openlibrary.plugins.upstream import forms
from openlibrary.plugins.upstream.account import get_login_error
from openlibrary.plugins.upstream.forms import vlogin
from openlibrary.plugins.upstream.mybooks import MyBooksTemplate, shelf_ids
from openlibrary.plugins.upstream.utils import icon_sprite_url, is_safe_redirect
from openlibrary.utils import ia_host_for_dev
from openlibrary.utils.dateutil import current_year
from openlibrary.utils.request_context import site, web_ctx_ip

if TYPE_CHECKING:
    from openlibrary.core.shell.user import ShellUser

logger = logging.getLogger("openlibrary.fastapi.account")

# The verification challenge cookie expires in 30 days.
VERIFICATION_COOKIE_EXPIRES_SECONDS = 30 * 24 * 60 * 60

router = APIRouter()
pages = APIRouter(route_class=SitePageRoute)

SHOW_INTERNAL_IN_SCHEMA = get_ol_env().LOCAL_DEV


class AnonymizeResponse(BaseModel):
    new_username: str = Field(description="The new anonymous username assigned to the patron")
    booknotes_count: int = Field(description="Number of booknotes deleted")
    ratings_count: int = Field(description="Number of ratings anonymized")
    observations_count: int = Field(description="Number of observations anonymized")
    bookshelves_count: int = Field(description="Number of bookshelf entries anonymized")
    merge_request_count: int = Field(description="Number of merge requests updated")
    bestbooks_count: int = Field(description="Number of bestbook entries anonymized")


def _safe_redirect(url: str, default: str = "/") -> str:
    """Return url only if it is a same-origin path; fall back to default.

    Shares ``is_safe_redirect`` with web.py, so both servers accept the same redirects.
    """
    return url if is_safe_redirect(url) else default


def _cookie_secure() -> bool:
    # Secure cookies are dropped over plain http (Safari drops them even on
    # localhost), so only set Secure outside local dev. Read per request so
    # tests can override LOCAL_DEV.
    return not get_ol_env().LOCAL_DEV


def _follows_page(username: str, key: str, page: str, request: Request) -> SitePage:
    if not site.get().get(f"/people/{username}"):
        return SitePage(
            render_jinja_template("account/follows_notfound.html.jinja", path=request.url.path),
            page=PageMeta(title=_("%(path)s is not found", path=request.url.path)),
            status_code=status.HTTP_404_NOT_FOUND,
        )

    page_size = 25
    follow_count = PubSub.count_followers_sync(username) if key == "followers" else PubSub.count_following_sync(username)
    total_pages = max(1, ceil(follow_count / page_size))
    # Out-of-range pages are clamped, and anything that isn't a number is page 1.
    page_number = min(total_pages, max(1, int(page))) if page.isdigit() else 1
    offset = (page_number - 1) * page_size
    follows = PubSub.get_followers_sync(username, page_size, offset) if key == "followers" else PubSub.get_following_sync(username, page_size, offset)

    mb = MyBooksTemplate(username, "following")
    pending_action_msg = mb.get_pending_action_banner(request.cookies.get("pending_action") or "") if mb.me else ""
    title = _(key.capitalize())
    body = render_jinja_template(
        "account/follows.html.jinja",
        mb=mb,
        key=key,
        follows=follows,
        page=page_number,
        total_pages=total_pages,
        header_title=title,
        request_path=request.url.path + (f"?{request.url.query}" if request.url.query else ""),
        shelf_ids=shelf_ids(),
        year=current_year(),
        pending_action_msg=pending_action_msg,
    )
    return SitePage(body, page=PageMeta(title=title))


@pages.get("/people/{username}/followers")
def followers(username: str, request: Request, page: Annotated[str, Query()] = "1") -> SitePage:
    return _follows_page(username, "followers", page, request)


@pages.get("/people/{username}/following")
def following(username: str, request: Request, page: Annotated[str, Query()] = "1") -> SitePage:
    return _follows_page(username, "following", page, request)


@pages.get("/account/waitlist")
async def account_waitlist() -> RedirectResponse:
    return RedirectResponse("/account/loans", status_code=status.HTTP_303_SEE_OTHER)


def _login_redirect(request: Request) -> RedirectResponse:
    path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"/account/login?{urlencode({'redirect': path})}", status_code=status.HTTP_303_SEE_OTHER)


@pages.get("/account/privacy")
def account_privacy(request: Request) -> Response:
    if not (user := accounts.get_current_user()):
        return _login_redirect(request)
    body = render_jinja_template("account/privacy.html.jinja", user=user, prefs=user.preferences())
    return SitePage(body, page=PageMeta(title=_("Your Privacy on Open Library")))


@pages.post("/account/privacy")
def account_privacy_post(
    request: Request,
    public_readlog: Annotated[str, Form()] = "",
    safe_mode: Annotated[str, Form()] = "",
) -> RedirectResponse:
    if not (user := accounts.get_current_user()):
        return _login_redirect(request)
    if (user.get_safe_mode() == "yes") != (safe_mode == "yes"):
        app_metrics.safe_mode_change("on" if safe_mode == "yes" else "off")
    user.save_preferences({"public_readlog": public_readlog, "safe_mode": safe_mode})
    PubSub.toggle_privacy_sync(user.key.split("/")[-1], private=public_readlog == "no")
    response = RedirectResponse("/account", status_code=status.HTTP_303_SEE_OTHER)
    if safe_mode.lower() == "yes":
        response.set_cookie("sfw", safe_mode)
    else:
        response.delete_cookie("sfw")
    set_flash_cookie(response, "note", _("Notification preferences have been updated successfully."))
    return response


class AccountLoansResponse(BaseModel):
    """Response model for /account/loans.json."""

    loans: list[dict] = Field(
        ...,
        description="List of the user's current loans, each containing ocaid, book, resource_type, expiry, etc.",
    )
    waiting: list[dict] = Field(
        ...,
        description="The user's places on waiting lists, each with identifier (the ocaid), position, wl_size and status ('available' when it is their turn).",
    )


class AccountLoanHistoryResponse(BaseModel):
    """Response model for /account/loan-history.json."""

    loans_history: dict = Field(
        ...,
        description="Loan history data containing 'docs' (list of loan records), 'show_next' (bool), 'limit' (int), and 'page' (int).",
    )


class AuthTestResponse(BaseModel):
    """Response model for the auth test endpoint."""

    username: str | None = Field(None, description="The username if authenticated")
    user_key: str | None = Field(None, description="The full user key if authenticated")
    timestamp: str | None = Field(None, description="The cookie timestamp if authenticated")
    is_authenticated: bool = Field(..., description="Whether the user is authenticated")
    error: str | None = Field(None, description="Error message if authentication failed")
    cookie_name: str = Field(..., description="The name of the session cookie")
    cookie_value: str | None = Field(None, description="The raw cookie value (for debugging)")
    cookie_parsed: dict = Field(..., description="Parsed cookie components")


@router.get("/account/test.json", response_model=AuthTestResponse, tags=["internal"], include_in_schema=SHOW_INTERNAL_IN_SCHEMA)
async def check_authentication(
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(get_authenticated_user)],
) -> AuthTestResponse:
    """
    Check endpoint to verify authentication is working correctly.

    This endpoint reads the session cookie, decodes it, and returns information
    about the authenticated user. It's useful for testing the authentication
    middleware without requiring a full login flow.

    Returns:
        AuthTestResponse: Information about the authentication status

    Example:
        # With valid session cookie
        curl http://localhost:8080/account/test.json \\
            -b "session=/people/openlibrary%2C2026-01-18T17%3A25%3A46%2C7897f%24841a3bd2f8e9a5ca46f505fa557d57bd"

        # Without cookie
        curl http://localhost:8080/account/test.json
    """

    cookie_name = LOGIN_COOKIE_NAME
    cookie_value = request.cookies.get(cookie_name)

    # Parse the cookie for debugging
    cookie_parsed = {}
    if cookie_value:
        decoded = unquote(cookie_value)
        parts = decoded.split(",")
        cookie_parsed = {
            "raw_decoded": decoded,
            "parts": parts,
            "num_parts": len(parts),
        }
        if len(parts) == 3:
            cookie_parsed["user_key"] = parts[0]
            cookie_parsed["timestamp"] = parts[1]
            cookie_parsed["hash"] = parts[2][:20] + "..." if len(parts[2]) > 20 else parts[2]

    return AuthTestResponse(
        username=user.username if user else None,
        user_key=user.user_key if user else None,
        timestamp=user.timestamp if user else None,
        is_authenticated=user is not None,
        error=None,
        cookie_name=cookie_name,
        cookie_value=(cookie_value[:50] + "..." if cookie_value and len(cookie_value) > 50 else cookie_value),
        cookie_parsed=cookie_parsed,
    )


@router.get("/account/protected.json", tags=["internal"], include_in_schema=SHOW_INTERNAL_IN_SCHEMA)
async def protected_endpoint(
    user: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
) -> dict:
    """
    Example of a protected endpoint that requires authentication.

    This endpoint will return 401 Unauthorized if the user is not authenticated.

    Returns:
        dict: Success message with user information

    Raises:
        HTTPException: 401 if not authenticated
    """
    return {
        "message": f"Hello {user.username}!",
        "user_key": user.user_key,
        "timestamp": user.timestamp,
    }


@router.get("/account/optional.json", tags=["internal"], include_in_schema=SHOW_INTERNAL_IN_SCHEMA)
async def optional_auth_endpoint(
    user: Annotated[AuthenticatedUser | None, Depends(get_authenticated_user)],
) -> dict:
    """
    Example of an endpoint with optional authentication.

    This endpoint works for both authenticated and unauthenticated users,
    returning different information based on auth status.

    Returns:
        dict: Response with user info or anonymous message
    """
    if user:
        return {
            "message": f"Welcome back, {user.username}!",
            "user_key": user.user_key,
            "timestamp": user.timestamp,
            "is_authenticated": True,
        }
    else:
        return {
            "message": "Hello, anonymous user!",
            "is_authenticated": False,
        }


@router.get("/account/loans.json", response_model=AccountLoansResponse)
def account_loans_json(
    _: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
) -> dict:
    try:
        return legacy_account.get_account_loans_json(accounts.get_current_user())
    except Exception:
        if get_ol_env().LOCAL_DEV:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Loan data requires credentials for the production Internet Archive server and is not available in the local development environment.",
            )
        raise


@router.get("/account/loan-history.json", response_model=AccountLoanHistoryResponse)
def account_loan_history_json(
    request: Request,
    _: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
    page: Annotated[int, Query(ge=1)] = 1,
) -> dict:
    try:
        return legacy_account.get_account_loan_history_json(accounts.get_current_user(), page, s3_cookie=request.cookies.get("s3"))
    except AccountNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception:
        if get_ol_env().LOCAL_DEV:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Loan history requires credentials for the production Internet Archive server and is not available in the local development environment.",
            )
        raise


class LoginForm(BaseModel):
    """Login form data - matches web.py's web.input defaults.

    All fields default like web.py's `web.input(username="", password="",
    redirect=None, ...)`: in particular username/password are optional so an
    S3-key login (access/secret) can be posted without them, and an empty
    redirect means "no redirect", which falls back to /account/books.
    """

    username: str = ""
    password: str = ""
    remember: bool = False
    redirect: str = ""
    action: str = ""
    access: str | None = None
    secret: str | None = None
    test: bool = False


def _set_login_cookies_on_response(
    response: Response,
    audit: dict,
    ol_username: str,
    email: str = "",
    remember: bool = False,
) -> OpenLibraryAccount | None:
    """Set all session cookies after a successful login.

    Mirrors web.py's _set_login_cookies (session, pd, s3, sfw, yrg_banner).
    Returns the OL account for post-login actions.
    """
    expires = 3600 * 24 * 365 if remember else None

    # Session cookie (same format as web.py's Account.generate_login_code())
    response.set_cookie(
        LOGIN_COOKIE_NAME,
        generate_login_code_for_user(ol_username),
        max_age=expires,
        httponly=True,
        secure=_cookie_secure(),
        samesite="lax",
    )

    # Print disability access flag (empty value deletes the cookie, like web.py)
    response.set_cookie(
        "pd",
        "1" if audit.get("special_access") else "",
        max_age=expires if audit.get("special_access") else 0,
    )

    # Encrypted s3 cookie when IA returned S3 keys (same semantics as legacy)
    if s3_keys := audit.get("s3_keys"):
        token = encrypt_s3_keys(s3_keys["access"], s3_keys["secret"])
        response.set_cookie(
            "s3",
            token,
            max_age=expires,
            httponly=True,
            secure=_cookie_secure(),
            samesite="lax",
        )

    # Safe-mode and yearly-reading-goal banner cookies
    ol_account = OpenLibraryAccount.get_by_email(email) if email else None
    if ol_account and (ol_user := ol_account.get_user()):
        sfw_value = "yes" if ol_user.get_safe_mode() == "yes" else ""
        response.set_cookie("sfw", sfw_value, max_age=expires if sfw_value else 0)
        if pref_key := ol_user.preferences().get("yrg_banner_pref"):
            response.set_cookie(pref_key, "1", max_age=3600 * 24 * 365)

    return ol_account


def _json_login_error(error: str) -> JSONResponse:
    """web.py's account_login_json 400 body: {"error", "errorDisplayString"}."""
    return JSONResponse(
        status_code=status.HTTP_400_BAD_REQUEST,
        content={"error": error, "errorDisplayString": get_login_error(error)},
    )


@contextmanager
def _web_ctx_cookies(cookie_header: str) -> Generator[None]:
    # web.cookies() parses web.ctx.env once and caches the result in web.ctx, which belongs to the
    # thread. Threadpool threads are reused, so clear the cache or the last request's cookies leak in.
    web.ctx.env = {"HTTP_COOKIE": cookie_header}
    web.ctx.pop("_parsed_cookies", None)
    try:
        yield
    finally:
        web.ctx.pop("env", None)
        web.ctx.pop("_parsed_cookies", None)


def _audit_accounts_sync(client_ip: str, cookie_header: str, **kwargs) -> Any:
    # audit_accounts can create or activate the OL account, which writes an
    # Infobase transaction stamped with web.ctx.ip; FastAPI never sets it.
    # It reads the print-disability request ("pda" cookie) with web.cookies().
    with web_ctx_ip(client_ip), _web_ctx_cookies(cookie_header):
        return audit_accounts(**kwargs)


def _login_sync(client_ip: str, cookie_header: str, username: str, password: str) -> None:
    with web_ctx_ip(client_ip), _web_ctx_cookies(cookie_header):
        site.get().login(username, password)


async def _audit_accounts(request: Request, client_ip: str, **kwargs) -> Any:
    # Two logins of a new patron at once would both try to create its OL account; Infobase fails one of them.
    login = (kwargs["email"] or kwargs["s3_access_key"] or "").lower()
    async with async_cache.cache.lock(f"login:{hashlib.sha256(login.encode()).hexdigest()}", expire=30, check_interval=0.1):
        # audit_accounts blocks on calls to IA and Infobase, so keep it off the event loop.
        return await run_in_threadpool(_audit_accounts_sync, client_ip, request.headers.get("cookie", ""), **kwargs)


async def _login_json(request: Request, client_ip: str) -> Response:
    """Mirror web.py's account_login_json for JSON request bodies.

    S3 keys (access/secret) log the user in directly; in local development
    username/password falls back to infogami's own login, exactly like legacy.
    """
    body = await request.json()
    access = body.get("access")
    secret = body.get("secret")
    test = body.get("test", False)

    # Try S3 authentication first, fallback to infogami user/pass
    if access and secret:
        audit = await _audit_accounts(
            request,
            client_ip,
            email=None,
            password=None,
            require_link=True,
            s3_access_key=access,
            s3_secret_key=secret,
            test=test,
        )
        if error := audit.get("error"):
            return _json_login_error(error)
        if not (ol_username := audit.get("ol_username")):
            return _json_login_error("undefined_error")
        email = audit.get("ia_email") or audit.get("ol_email")
        response = Response(status_code=status.HTTP_200_OK)
        _set_login_cookies_on_response(response, audit, ol_username, email=email or "")
        return response

    # Fallback to infogami user/pass (same as legacy). The native-password
    # login is for local development only; elsewhere JSON logins require S3 keys.
    if not get_ol_env().LOCAL_DEV:
        return _json_login_error("undefined_error")
    username = body.get("username", "")
    password = body.get("password", "")
    try:
        await run_in_threadpool(_login_sync, client_ip, request.headers.get("cookie", ""), username, password)
    except Exception as e:  # noqa: BLE001 - mirror web.py, which 400s on any login failure
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    response = Response(status_code=status.HTTP_200_OK)
    response.set_cookie(
        LOGIN_COOKIE_NAME,
        site.get()._conn.get_auth_token() or "",
        httponly=True,
        secure=_cookie_secure(),
        samesite="lax",
    )
    return response


async def _perform_post_login_action(response: Response, action: str, ol_account: OpenLibraryAccount | None) -> None:
    """Mirror web.py's perform_post_login_action (follow subscriptions).

    Subscribes the user and queues the confirmation flash on the response.
    Unknown actions are ignored, same as legacy.
    """
    if not action:
        return
    op, _, args = action.partition(":")
    if op != "follow" or not args or not ol_account:
        return
    if publisher_account := OpenLibraryAccount.get_by_username(args):
        await PubSub.subscribe(subscriber=ol_account.username, publisher=args)
        publisher_name = publisher_account["data"]["displayname"]
        set_flash_cookie(response, "note", f"You are now following {publisher_name}!")


def _login_error_response(
    redirect: str,
    action: str,
    username: str,
    message: str,
    flashes: list[tuple[FlashType, str]] | None = None,
) -> Response:
    """Redirect back to the login form with the error shown as a flash banner.

    Mirrors web.py's render_error (form re-shown, inputs preserved, message
    displayed): GET /account/login is still rendered by web.py, which reads
    the flash cookie in the site layout.
    """
    params = {"redirect": redirect, "action": action}
    if username:
        params["username"] = username
    response = Response(
        status_code=status.HTTP_303_SEE_OTHER,
        headers={"Location": f"/account/login?{urlencode(params)}"},
    )
    set_flash_cookies(response, [*(flashes or []), ("error", message)])
    return response


@router.post("/account/login")
async def login(
    request: Request,
    form_data: Annotated[LoginForm, Form()],
    client_ip: ClientIpDep,
) -> Response:
    """
    Login endpoint - works identically to web.py version.

    This endpoint:
    1. Validates email/password against Internet Archive
    2. Creates/links OpenLibrary account if needed
    3. Sets session cookie and other cookies
    4. Redirects to target page

    This reuses all existing authentication logic from the legacy system.
    """

    # A JSON body follows web.py's account_login_json: S3 keys (access/secret)
    # are required for password-less login.
    if (request.headers.get("content-type") or "").lower().startswith("application/json"):
        return await _login_json(request, client_ip)

    # web.py's web.input() merges query string params with the posted form
    # (the public openlibrary/api.py client logs in via query string).
    q = request.query_params
    username = form_data.username or q.get("username", "")
    password = form_data.password or q.get("password", "")
    remember = form_data.remember or q.get("remember", "").lower() in ("yes", "true", "on", "1")
    redirect = form_data.redirect or q.get("redirect", "")
    action = form_data.action or q.get("action", "")
    access = form_data.access or q.get("access") or request.headers.get("x-s3-access")
    secret = form_data.secret or q.get("secret") or request.headers.get("x-s3-secret")
    test = form_data.test or q.get("test", "").lower() in ("yes", "true", "on", "1")

    # Call the EXACT same audit function that web.py uses
    audit = await _audit_accounts(
        request,
        client_ip,
        email="" if (access and secret) else username,
        password=password,
        require_link=True,
        s3_access_key=access,
        s3_secret_key=secret,
        test=test,
    )

    # Authentication errors go back to the login form with a message,
    # mirroring web.py's render_error
    if error := audit.get("error"):
        return _login_error_response(redirect, action, username, get_login_error(error))

    # Extract user info from audit result
    ol_username = audit.get("ol_username")
    if not ol_username:
        return _login_error_response(redirect, action, username, get_login_error("undefined_error"))

    # web.py lands on the account books page whenever the redirect is missing,
    # unsafe, or loops back to an account page.
    blacklist = ["/account/login", "/account/create", "/account/verify"]
    is_valid_redirect = True
    redirect_url = _safe_redirect(redirect, default="")
    if not redirect_url or any(path in redirect_url for path in blacklist):
        is_valid_redirect = False
        redirect_url = "/account/books"

    # Create response with redirect
    response = Response(
        status_code=status.HTTP_303_SEE_OTHER,
        headers={"Location": redirect_url},
    )

    if is_valid_redirect:
        response.delete_cookie("pending_action")

    email = ("" if (access and secret) else username) or audit.get("ia_email") or audit.get("ol_email")

    ol_account = _set_login_cookies_on_response(response, audit, ol_username, email=email, remember=remember)

    if ol_account and request.cookies.get("pda"):
        set_flash_cookie(
            response,
            "info",
            _(
                "Thank you for registering an Open Library account and "
                "requesting special print disability access. You should receive "
                "an email detailing next steps in the process."
            ),
        )
        response.delete_cookie("pda")

    # Perform any post-login action (same as web.py's perform_post_login_action)
    await _perform_post_login_action(response, action, ol_account)

    app_metrics.login("password")

    return response


@router.post("/account/login.json", include_in_schema=False)
async def login_json(request: Request, client_ip: ClientIpDep) -> Response:
    """Log in with S3 keys from a JSON body, as archive.org does.

    web.py's ``account_login_json`` served this URL and parsed the body as JSON
    regardless of its content type; the .json suffix keeps that contract.
    """
    return await _login_json(request, client_ip)


@router.post("/account/audit", include_in_schema=False)
async def account_audit(
    request: Request,
    client_ip: ClientIpDep,
    email: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    test: Annotated[str, Form()] = "",
) -> JSONResponse:
    """Report what ``audit_accounts`` makes of an email and password, without logging in.

    The form fields fall back to the query string, as web.py's ``web.input()``
    merged them, and the raw result is the JSON body.
    """
    q = request.query_params
    result = await _audit_accounts(
        request,
        client_ip,
        email=email or q.get("email", ""),
        password=password or q.get("password", ""),
        s3_access_key=None,
        s3_secret_key=None,
        test=(test or q.get("test", "")).lower() == "true",
    )
    return JSONResponse(result)


@router.post("/account/login/otp/issue")
def login_otp_issue(
    request: Request,
    email: Annotated[str, Form(min_length=1)],
) -> JSONResponse:
    """Email a one-time password to the address the OTP login dialog submitted.

    Only a 429 from archive.org changes the status; every other error is a 200.
    """
    originating_ip = request.headers.get("x-forwarded-for") or (request.client.host if request.client else "")
    result = InternetArchiveAccount.issue_otp(email, originating_ip=originating_ip)
    if result.get("success"):
        return JSONResponse({"success": True})
    if result.get("code", 200) == 429:
        return JSONResponse({"error": "rate_limited"}, status_code=status.HTTP_429_TOO_MANY_REQUESTS)
    return JSONResponse({"error": result.get("error", "otp_issue_failed")})


@router.get("/account/verify")
async def account_verify(
    request: Request,
    client_ip: ClientIpDep,
    t: Annotated[str, Query()] = "",
    redirect: Annotated[str, Query()] = "",
) -> Response:
    """Verify the token in a signup email, then log the patron in."""
    if not t:
        return Response(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/account/create"})

    result = await run_in_threadpool(InternetArchiveAccount.verify, token=t)
    if "error" in result:
        app_metrics.email_verification("failed")
        if await run_in_threadpool(accounts.get_current_user):
            return Response(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/account/books"})
        response = Response(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/account/create"})
        set_flash_cookie(
            response,
            "error",
            _("Verification failed. The link may be invalid or expired. Please try registering again."),
        )
        return response

    app_metrics.email_verification("ok")
    flashes: list[tuple[FlashType, str]] = [("success", _("Your email has been verified. You are now logged in."))]

    audit = await _audit_accounts(
        request,
        client_ip,
        email=None,
        password=None,
        require_link=True,
        s3_access_key=result["s3"]["access"],
        s3_secret_key=result["s3"]["secret"],
        test=False,
    )
    if error := audit.get("error"):
        response = _login_error_response(redirect, "", "", get_login_error(error), flashes=flashes)
        response.set_cookie("ol_activation", "1", max_age=300)
        return response
    if not (ol_username := audit.get("ol_username")):
        response = _login_error_response(redirect, "", "", get_login_error("undefined_error"), flashes=flashes)
        response.set_cookie("ol_activation", "1", max_age=300)
        return response

    blacklist = ["/account/login", "/account/create", "/account/verify"]
    redirect_url = _safe_redirect(redirect, default="")
    is_valid_redirect = True
    if not redirect_url or any(path in redirect_url for path in blacklist):
        is_valid_redirect = False
        redirect_url = "/account/books"

    response = Response(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": redirect_url})
    if is_valid_redirect:
        response.delete_cookie("pending_action")

    audit_email = audit.get("ia_email") or audit.get("ol_email") or ""
    ol_account = _set_login_cookies_on_response(response, audit, ol_username, email=audit_email)
    response.set_cookie("ol_activation", "1", max_age=300)

    if ol_account and request.cookies.get("pda"):
        flashes.append(
            (
                "info",
                _(
                    "Thank you for registering an Open Library account and "
                    "requesting special print disability access. You should receive "
                    "an email detailing next steps in the process."
                ),
            )
        )
        response.delete_cookie("pda")
    set_flash_cookies(response, flashes)

    app_metrics.login("email_verification")
    return response


@router.post("/account/login/otp/redeem")
async def login_otp_redeem(
    request: Request,
    client_ip: ClientIpDep,
    email: Annotated[str, Form(min_length=1)],
    otp: Annotated[str, Form(min_length=1)],
    redirect: Annotated[str, Form()] = "",
) -> JSONResponse:
    """Log a patron in with the one-time password the login dialog submitted.

    Sets the same login cookies as the password login and returns the
    sanitized path the browser navigates to.
    """
    originating_ip = request.headers.get("x-forwarded-for") or (request.client.host if request.client else "")
    result = await run_in_threadpool(InternetArchiveAccount.redeem_otp, email, otp, originating_ip=originating_ip)
    if not result.get("success"):
        return JSONResponse({"error": result.get("error", "invalid_otp")})

    values = result.get("values", {})
    # Graceful migration: use S3 keys if redeem_otp returned them directly (current
    # xauthn behavior); fall through to issue_key once #12942 is deployed to prod.
    if not (s3_keys := values.get("s3")):
        s3_keys = await run_in_threadpool(InternetArchiveAccount.issue_s3_key, email=email, token=values.get("token"))
    if not s3_keys:
        return JSONResponse({"error": "otp_redeem_incomplete"})

    audit = await _audit_accounts(
        request,
        client_ip,
        email=None,
        password=None,
        require_link=True,
        s3_access_key=s3_keys["access"],
        s3_secret_key=s3_keys["secret"],
        test=False,
    )
    if error := audit.get("error"):
        return JSONResponse({"error": error})
    if not (ol_username := audit.get("ol_username")):
        return JSONResponse({"error": "undefined_error"})

    redirect_url = _safe_redirect(redirect, default="")
    # Reject login loops, as web.py did.
    if not redirect_url or any(path in redirect_url for path in ("/account/login", "/account/create")):
        redirect_url = "/account/books"

    response = JSONResponse({"success": True, "redirect": redirect_url})
    audit_email = audit.get("ia_email") or audit.get("ol_email") or ""
    _set_login_cookies_on_response(response, audit, ol_username, email=audit_email)
    return response


#: The lending-partner OTP service below answers 503 to every call while it is off.
#: It is off pending a redesign of how lending nodes verify patrons; see docs/core/otp-service.md.
OTP_SERVICE_ENABLED = False

#: HTTP status for each way a lending partner's OTP request can be refused.
OTP_ERROR_STATUS: Final = {
    "otp_service_disabled": status.HTTP_503_SERVICE_UNAVAILABLE,
    "missing_or_invalid_authorization": status.HTTP_401_UNAUTHORIZED,
    "unauthorized": status.HTTP_401_UNAUTHORIZED,
    "auth_service_unavailable": status.HTTP_503_SERVICE_UNAVAILABLE,
    "missing_keys": status.HTTP_400_BAD_REQUEST,
    "challenge_failed": status.HTTP_403_FORBIDDEN,
    "ratelimit": status.HTTP_429_TOO_MANY_REQUESTS,
    "otp_mismatch": status.HTTP_401_UNAUTHORIZED,
}


def _mask_email(email: str) -> str:
    """`alice@example.org` -> `al***@example.org`, so a log line is useful for
    support without writing a patron's full address into the request logs."""
    local, _, domain = (email or "").partition("@")
    return f"{local[:2]}***@{domain}" if domain else "***"


def _otp_error(operation: str, code: str, service_ip: str = "", email: str = "", **extra) -> JSONResponse:
    """Refuse an OTP request: set a real HTTP status, log it, return the body.

    The JSON body keeps exactly the shape it had before, so existing callers that
    only read `error` are unaffected; the status code and the log line are added
    on top.

    The log line is the point. Requests to these endpoints fan out across
    many web pods, so without a greppable record naming the `service_ip` the
    request actually presented, there is no way to tell which pod served a
    given call or why it was refused.
    """
    logger.warning(
        "otp %s refused: error=%s service_ip=%r email=%s extra=%s",
        operation,
        code,
        service_ip,
        _mask_email(email),
        extra or "-",
    )
    return JSONResponse(
        {"error": code, **extra},
        status_code=OTP_ERROR_STATUS.get(code, status.HTTP_400_BAD_REQUEST),
    )


def _parse_low_auth_header(header: str) -> tuple[str, str]:
    """Parse 'Authorization: LOW access:secret'.
    Returns (access, secret) or raises ValueError if missing/malformed/empty."""
    if not header.startswith("LOW "):
        raise ValueError("Missing or invalid Authorization header")
    _, keys = header.split("LOW ", 1)
    if ":" not in keys:
        raise ValueError("Malformed authorization keys")
    access, secret = keys.split(":", 1)
    access, secret = access.strip(), secret.strip()
    if not access or not secret:
        raise ValueError("Empty access or secret key")
    return access, secret


async def _require_s3_auth(request: Request, operation: str) -> JSONResponse | None:
    """Validate the request's IA S3 credentials. Returns None on success or an error response."""
    service_ip = request.headers.get("x-forwarded-for", "")
    try:
        s3_access, s3_secret = _parse_low_auth_header(request.headers.get("authorization", ""))
    except ValueError:
        return _otp_error(operation, "missing_or_invalid_authorization", service_ip)
    try:
        result = await run_in_threadpool(InternetArchiveAccount.s3auth, s3_access, s3_secret)
    except requests.RequestException:
        return _otp_error(operation, "auth_service_unavailable", service_ip)
    if "error" in result:
        if result.get("code", 400) >= 500:
            return _otp_error(operation, "auth_service_unavailable", service_ip)
        return _otp_error(operation, "unauthorized", service_ip)
    return None


@router.post("/account/otp/issue")
async def otp_service_issue(
    request: Request,
    email: Annotated[str | None, Form()] = None,
    ip: Annotated[str | None, Form()] = None,
    challenge_url: Annotated[str | None, Form()] = None,
    sendmail: Annotated[str | None, Form()] = None,
) -> JSONResponse:
    """Issue a one-time password to a lending partner's patron."""
    if not OTP_SERVICE_ENABLED:
        return _otp_error("issue", "otp_service_disabled", request.headers.get("x-forwarded-for", ""))
    if err := await _require_s3_auth(request, "issue"):
        return err

    q = request.query_params
    email = (email if email is not None else q.get("email", "")).replace(" ", "+").lower()
    ip = ip if ip is not None else q.get("ip", "")
    challenge_url = challenge_url if challenge_url is not None else q.get("challenge_url", "")
    should_send = (sendmail if sendmail is not None else q.get("sendmail", "true")).lower() == "true"
    service_ip = request.headers.get("x-forwarded-for") or ""

    values = {"email": email, "ip": ip, "service_ip": service_ip}
    if missing_fields := [key for key in ("email", "ip", "service_ip") if not values[key]]:
        return _otp_error("issue", "missing_keys", service_ip, email, missing_keys=missing_fields)

    # Challenge currently does not work due to Firewall/Proxy limitations
    if challenge_url and not await run_in_threadpool(OTP.verify_service, service_ip, challenge_url):
        return _otp_error("issue", "challenge_failed", service_ip, email)
    if error := await run_in_threadpool(OTP.is_ratelimited, service_ip=service_ip, email=email, ip=ip):
        return _otp_error("issue", "ratelimit", service_ip, email, ratelimit=error["ratelimit"])

    otp = OTP.generate(service_ip, email, ip)
    if should_send:
        await run_in_threadpool(
            web.sendmail,
            config.from_address,
            email,
            subject="Your One Time Password",
            message=web.safestr(f"Your one time password is: {otp.upper()}"),
        )
    # Logged so an issue can be correlated with its later redeem. `service_ip`
    # is an ingredient of the OTP's HMAC, so when a redeem fails with
    # otp_mismatch, comparing this value against the redeem's is the first
    # thing worth checking — and requests fan across many web pods, so without a
    # log line there is nothing to compare.
    logger.info("otp issue ok: service_ip=%r email=%s ip=%r sendmail=%s", service_ip, _mask_email(email), ip, should_send)
    return JSONResponse({"success": "issued"})


@router.post("/account/otp/redeem")
async def otp_service_redeem(
    request: Request,
    email: Annotated[str | None, Form()] = None,
    ip: Annotated[str | None, Form()] = None,
    otp: Annotated[str | None, Form()] = None,
) -> JSONResponse:
    """Redeem a one-time password a lending partner's patron submitted."""
    if not OTP_SERVICE_ENABLED:
        return _otp_error("redeem", "otp_service_disabled", request.headers.get("x-forwarded-for", ""))
    if err := await _require_s3_auth(request, "redeem"):
        return err

    q = request.query_params
    email = (email if email is not None else q.get("email", "")).replace(" ", "+").lower()
    ip = ip if ip is not None else q.get("ip", "")
    otp = otp if otp is not None else q.get("otp", "")
    service_ip = request.headers.get("x-forwarded-for") or ""

    values = {"email": email, "ip": ip, "service_ip": service_ip, "otp": otp}
    if missing_fields := [key for key in ("email", "ip", "service_ip", "otp") if not values[key]]:
        return _otp_error("redeem", "missing_keys", service_ip, email, missing_keys=missing_fields)
    if OTP.is_valid(email, ip, service_ip, otp):
        logger.info("otp redeem ok: service_ip=%r email=%s ip=%r", service_ip, _mask_email(email), ip)
        return JSONResponse({"success": "redeemed"})
    # A mismatch is usually a typo, but it is also what a `service_ip` that
    # differed between issue and redeem looks like — same payload, different
    # HMAC. Log both so the two cases can be told apart.
    return _otp_error("redeem", "otp_mismatch", service_ip, email)


@nonblocking
@router.post("/account/logout")
async def logout(request: Request) -> Response:
    """
    Logout endpoint - clears authentication cookies.

    This mirrors the web.py logout functionality.
    """

    # Return to the referring page (same as infogami logout). Browsers send the
    # full URL, so only honor same-origin referrers -- a forged Referer must
    # not bounce patrons offsite (legacy web.py redirects it raw).
    parsed_referer = urlparse(request.headers.get("referer", "/"))
    if parsed_referer.netloc and parsed_referer.netloc != request.headers.get("host", ""):
        location = "/"
    else:
        referer_path = parsed_referer.path or "/"
        if parsed_referer.query:
            referer_path += f"?{parsed_referer.query}"
        location = _safe_redirect(referer_path, default="/")

    response = Response(
        status_code=status.HTTP_303_SEE_OTHER,
        headers={"Location": location},
    )

    # Clear all auth cookies (same as web.py does), including ``vf``.
    response.delete_cookie(LOGIN_COOKIE_NAME)
    response.delete_cookie("pd")
    response.delete_cookie("s3", httponly=True, secure=_cookie_secure(), samesite="lax")
    response.delete_cookie("sfw")
    response.delete_cookie("vf", httponly=True, secure=_cookie_secure(), samesite="lax")

    return response


class AccountValidationResponse(BaseModel):
    """Response model for /account/validate."""

    email: str | None = Field(None, description="Why the email can't be used, or null if it can")
    username: str | None = Field(None, description="Why the username can't be used, or null if it can")


async def _ia_username_exists(username: str) -> bool | None:
    """Whether archive.org has a patron with this username; None if it couldn't be checked."""
    url = f"https://archive.org/metadata/@{username}"
    try:
        # archive.org takes about 2.5 s to answer for a username it doesn't have.
        response = await ia.get_async_session().get(url, timeout=5, extensions={"server_timing": "ia-username"})
        return bool(response.json())
    except httpx2.HTTPError, ValueError:
        return None


async def _validate_username(username: str) -> str | None:
    if await run_in_threadpool(OpenLibraryAccount.get_by_username, username):
        return _("Username unavailable")
    # Only usernames signup accepts go into the archive.org URL: a "/", "?" or ".." would change the path it requests.
    if vlogin.rexp.fullmatch(username) and await _ia_username_exists(username):
        return _("Username unavailable")
    return None


def _validate_email(email: str) -> str | None:
    if OpenLibraryAccount.get_by_email(email):
        return _("Email already registered")
    if InternetArchiveAccount.get(email=email):
        return _("An Internet Archive account already exists with this email")
    return None


@router.get("/account/validate", response_model=AccountValidationResponse)
@router.get("/account/validate.json", response_model=AccountValidationResponse, include_in_schema=False)
async def account_validate(
    email: Annotated[str | None, Query()] = None,
    username: Annotated[str | None, Query()] = None,
) -> AccountValidationResponse:
    """Check whether a signup email or username is still available.

    Each field is checked only when its query parameter is present, and its error
    message is null when the value can be used.
    """
    return AccountValidationResponse(
        email=await run_in_threadpool(_validate_email, email) if email is not None else None,
        username=await _validate_username(username) if username is not None else None,
    )


# Error code returned (as the JSON "detail") when the IA account has no linked Open Library account. Internet
# Archive's account deletion matches on this exact value to skip the OL step, so a 404 from anything else (a
# missing route, a proxy) is still treated as a failure and never silently skips anonymization.
NO_LINKED_ACCOUNT = "no_linked_account"

# IA signs anonymize messages to expire 60 seconds out. Refuse expiries further out than this, so a signed message
# can't be made to live forever (float() also accepts "inf" and "nan", which never expire).
MAX_ANONYMIZE_EXPIRY_SEC = 300


def _parse_anonymize_msg(msg: str) -> str | None:
    """Return the itemname that a signed anonymize message names, or None for the legacy form.

    Internet Archive signs ``anonymize:<itemname>:<expiry>``, so the digest is bound to one account. The legacy form
    ``anonymize:<expiry>`` names no account and is accepted only until IA has deployed the bound form.

    Raises ValueError if the message is not an anonymize message, or its expiry is not a finite time within
    MAX_ANONYMIZE_EXPIRY_SEC from now. (HMACToken.verify checks whether it has passed.)
    """
    parts = msg.split(":")
    if parts[0] != "anonymize" or len(parts) not in (2, 3):
        raise ValueError("Not an anonymize message")
    expiry = float(parts[-1])
    if not math.isfinite(expiry) or expiry > time.time() + MAX_ANONYMIZE_EXPIRY_SEC:
        raise ValueError("Expiry too far out")
    if len(parts) == 3:
        if not parts[1]:
            raise ValueError("Empty itemname")
        return parts[1]
    return None


@router.post(
    "/account/anonymize.json",
    response_model=AnonymizeResponse,
    tags=["internal"],
    include_in_schema=SHOW_INTERNAL_IN_SCHEMA,
)
async def anonymize_account(
    request: Request,
    client_ip: ClientIpDep,
    test: Annotated[str, Form()] = "false",
    digest: Annotated[str, Form()] = "",
    msg: Annotated[str, Form()] = "",
) -> AnonymizeResponse:
    """Anonymize the Open Library account linked to an Internet Archive account.

    Called server to server by Internet Archive when a patron deletes their IA account. Two factors authorize it: an
    HMAC over ``msg`` with the shared ``ia_sync_secret``, and the patron's own S3 keys in a ``LOW`` Authorization
    header. When ``msg`` names an itemname, it must match the account the S3 keys belong to.

    Responses: 200 anonymized; 404 ``no_linked_account`` when the IA account has no OL account (nothing to do, so IA
    may go on deleting); 400/401 bad request or credentials; 502 IA could not check the S3 keys; 500 anonymize failed.
    """
    test_mode = test == "true"

    try:
        signed_itemname = _parse_anonymize_msg(msg)
        if not HMACToken.verify(digest, msg, "ia_sync_secret", delimiter=":", unix_time=True):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Bad Request")
    except ExpiredTokenError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")
    except MissingKeyError:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Service Unavailable")

    auth_header = request.headers.get("authorization", "")
    try:
        _, keys = auth_header.split("LOW ", 1)
        s3_access, s3_secret = keys.split(":", 1)
        s3_access = s3_access.strip()
        s3_secret = s3_secret.strip()
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Malformed Authorization Header")

    try:
        xauthn_response = InternetArchiveAccount.s3auth(s3_access, s3_secret)
    except requests.RequestException:
        xauthn_response = {"error": "IA s3auth could not be reached"}
    if "error" in xauthn_response:
        if xauthn_response.get("code") in (401, 403):
            # IA rejected the keys
            app_metrics.anonymize_request("ia_auth_failed")
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")
        # Anything else (IA down, rate limited, an unexpected answer) means the keys weren't checked
        app_metrics.anonymize_request("ia_auth_unavailable")
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Bad Gateway")

    itemname = xauthn_response.get("itemname", "")
    if not itemname or (signed_itemname is not None and signed_itemname != itemname):
        # The S3 keys belong to a different account than the one IA signed for
        app_metrics.anonymize_request("itemname_mismatch")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")
    if signed_itemname is None:
        # TODO: refuse the legacy form once this counter stays at zero after IA deploys the bound form
        app_metrics.ANONYMIZE_LEGACY_MESSAGES.inc()

    try:
        ol_account = OpenLibraryAccount.get_by_link(itemname)
    except Exception as e:  # noqa: BLE001
        # Couldn't look: never answer "no linked account" for that
        logger.error(e)
        app_metrics.anonymize_request("lookup_failed")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal Server Error")
    if not ol_account:
        # No OL account, or it was already anonymized: nothing to do here. anonymize() removes the link only after
        # everything else has succeeded, so a half-finished anonymization still has its link and is retried below.
        app_metrics.anonymize_request("no_linked_account")
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NO_LINKED_ACCOUNT)

    try:
        # RunAs sets the auth token on the connection (via site ContextVar)
        # so that anonymize() can write to infobase as the target user.
        # This endpoint authenticates via HMAC+S3, not a user session, so
        # there is no auth token on the connection without RunAs.
        with RunAs(ol_account.username):
            result = await ol_account.anonymize(client_ip, test=test_mode)
    except Exception as e:  # noqa: BLE001
        logger.error(e)
        app_metrics.anonymize_request("anonymize_failed")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal Server Error")

    if not test_mode:
        app_metrics.anonymize_request("anonymized")
    return AnonymizeResponse(**result)


@router.get(
    "/internal/account/migration",
    tags=["internal"],
    include_in_schema=SHOW_INTERNAL_IN_SCHEMA,
)
def account_migration(
    client_ip: ClientIpDep,
    username: Annotated[str, Query()] = "",
    email: Annotated[str, Query()] = "",
    key: Annotated[str, Query()] = "",
) -> Response:
    """Link or create the archive.org account for an Open Library account.

    Internal test API, authenticated with the configured ``internal_tests_api_key``.
    """
    if key != lending.config_internal_tests_api_key:
        return JSONResponse({"error": "Authentication failed for private API"})

    if not username and not email:
        return JSONResponse({"error": "missing_fields"}, status_code=status.HTTP_400_BAD_REQUEST)

    with web_ctx_ip(client_ip):
        try:
            if username:
                ol_account = OpenLibraryAccount.get_by_username(username)
            else:
                ol_account = OpenLibraryAccount.get_by_email(email)
        except Exception:  # noqa: BLE001 - any lookup failure answers bad-account
            return JSONResponse({"error": "bad-account"})

        if not ol_account:
            return Response()

        ol_account.enc_password = "REDACTED"
        if ol_account.itemname:
            return JSONResponse(
                {
                    "status": "link-exists",
                    "username": ol_account.username,
                    "itemname": ol_account.itemname,
                    "email": ol_account.email.lower(),
                }
            )

        if ia_account := InternetArchiveAccount.get(email=ol_account.email.lower()):
            ol_account.link(ia_account.itemname)
            app_metrics.ia_account_link_change("link", "migration")
            return JSONResponse(
                {
                    "username": ol_account.username,
                    "status": "link-found",
                    "itemname": ia_account.itemname,
                    "ol-itemname": ol_account.itemname,
                    "email": ol_account.email.lower(),
                    "ia": ia_account,
                }
            )

        password = OpenLibraryAccount.generate_random_password(16)
        ia_account = InternetArchiveAccount.create(
            ol_account.username or ol_account.displayname,
            ol_account.email,
            password,
            verified=True,
            retries=legacy_account.USERNAME_RETRIES,
        )
        return JSONResponse(
            {
                "username": ol_account.username,
                "email": ol_account.email,
                "itemname": ia_account.itemname,
                "password": password,
                "status": "link-created",
            }
        )


# Not @nonblocking, only because it renders Jinja templates (the body and the site shell) on the event loop: the
# FileSystemLoader stats each template file on every render and reads and compiles it on a process's first use, and
# the language's translations are read on first use too. Everything else here is CPU only. Mark it once rendering does
# no file I/O.
@pages.get("/verify_human")
async def verify_human(
    next: Annotated[str, Query()] = "/",
) -> SitePage:
    """Render the human verification challenge page."""
    return SitePage(
        render_jinja_template("verify_human.html.jinja", next_url=_safe_redirect(next)),
        page=PageMeta(title=_("Human Verification"), disable_analytics=True),
    )


@nonblocking
@router.post("/verify_human", include_in_schema=False)
async def verify_human_challenge() -> Response:
    """Answer the challenge: set a signed ``vf`` cookie and confirm as JSON."""
    response = JSONResponse({"success": True})
    response.set_cookie(
        "vf",
        create_verification_cookie_value(),
        max_age=VERIFICATION_COOKIE_EXPIRES_SECONDS,
        secure=_cookie_secure(),
        httponly=True,
        samesite="lax",
    )
    return response


@pages.get("/account/email/forgot-ia")
async def account_email_forgot_ia() -> SitePage:
    body = render_jinja_template("account/email/forgot-ia.html.jinja", email="", err="")
    return SitePage(body, page=PageMeta(title=_("Forgot Your Email?")))


class _LookupFailed(Exception):
    """Why no archive.org email can be shown; the message is shown on the form."""


def _linked_ia_email(email: str, password: str) -> str:
    """The archive.org email linked to this Open Library login."""
    if not valid_email(email):
        raise _LookupFailed("Please enter a valid Open Library email")
    if not (ol_account := OpenLibraryAccount.get_by_email(email)):
        raise _LookupFailed("Sorry, this Open Library account does not exist")
    if OpenLibraryAccount.authenticate(email, password) != "ok":
        raise _LookupFailed("Incorrect password")
    if not (ia_account := ol_account.get_linked_ia_account()):
        raise _LookupFailed("Open Library Account not linked. Login with your Open Library credentials to connect or create an Archive.org account")
    return ia_account.email


@pages.post("/account/email/forgot-ia")
def account_email_forgot_ia_lookup(
    email: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
) -> SitePage:
    """Show the archive.org email linked to an Open Library account, once its password checks out.

    Both fields come from the form body only, so a password never travels in the URL.
    Every failure re-renders the form with its message.
    """
    page = "account/email/forgot-ia.html.jinja"
    try:
        body = render_jinja_template(page, email=_linked_ia_email(email, password), err="")
    except _LookupFailed as e:
        body = render_jinja_template(page, email="", err=str(e))
    return SitePage(body, page=PageMeta(title=_("Forgot Your Email?")))


def _recaptcha() -> recaptcha.Recaptcha | None:
    recap_config = getattr(config, "plugin_invisible_recaptcha", None)
    if recap_config and recap_config.public_key and recap_config.private_key:
        return recaptcha.Recaptcha(recap_config.public_key, recap_config.private_key)
    return None


def _render_create(form: forms.RegisterForm, request: Request, user: ShellUser | None, recap: recaptcha.Recaptcha | None) -> SitePage:
    origin = str(request.base_url).rstrip("/").replace("http:", "https:", 1)
    host = ia_host_for_dev(request.query_params.get("dev_host", ""))
    third_party_login_url = f"https://{host}/account/login.thirdparty.php?{urlencode({'origin': origin})}"
    body = render_jinja_template(
        "account/create.html.jinja",
        form=form,
        pd_options=get_pd_options(),
        user=user,
        displayname=user.displayname if user else "",
        third_party_login_url=third_party_login_url,
        icon_sprite=icon_sprite_url(),
        recaptcha=recap,
    )
    return SitePage(body, page=PageMeta(title=_("Sign Up to Open Library"), cssfile="signup"))


@pages.get("/account/create")
def account_create_form(request: Request, user: CurrentUserDep) -> SitePage:
    return _render_create(forms.Register(), request, user, _recaptcha())


@pages.post("/account/create")
def account_create(
    request: Request,
    response: Response,
    user: CurrentUserDep,
    client_ip: ClientIpDep,
    email: Annotated[str, Form()] = "",
    username: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    ia_newsletter: Annotated[str | None, Form()] = None,
    pd_request: Annotated[str | None, Form()] = None,
    pd_program: Annotated[str, Form()] = "",
    g_recaptcha_response: Annotated[str | None, Form(alias="g-recaptcha-response")] = None,
) -> SitePage:
    """Create the Internet Archive account, then show the check-your-email page."""
    form = forms.Register()
    recap = _recaptcha()
    valid = form.validates({"email": email, "username": username, "password": password})
    if valid and recap is not None:
        valid = recap.validate_response(g_recaptcha_response, remoteip=client_ip)
    if not valid:
        return _render_create(form, request, user, recap)

    try:
        # The values here must stay in sync with IA's MAILING_LIST_KEYS; the
        # announcements checkbox subscribes to both lists.
        notifications = ["ml_best_of", "ml_updates"] if ia_newsletter is not None else []
        InternetArchiveAccount.create(
            screenname=form.username.value,
            email=form.email.value,
            password=form.password.value,
            notifications=notifications,
            verified=False,
            retries=legacy_account.USERNAME_RETRIES,
        )
        app_metrics.signup("ok")
    except OLAuthenticationError as e:
        app_metrics.signup("failed")
        form.note = get_login_error(str(e))
        if sentry and sentry.enabled:
            extra = {"response": e.response} if hasattr(e, "response") else None
            sentry.capture_exception(e, extras=extra)
        return _render_create(form, request, user, recap)

    if pd_request is not None and pd_program:
        response.set_cookie("pda", pd_program)
    return SitePage(
        render_jinja_template("account/verify.html.jinja", username=form.username.value, email=form.email.value),
        page=PageMeta(title=_("Verification email sent")),
    )
