"""Handlers for borrowing books"""

import contextlib
import hashlib
import hmac
import json
import logging
import time
import urllib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

import httpx2
import web
from markupsafe import Markup, escape
from pydantic import BaseModel, Field

from infogami import config
from infogami.infobase.utils import parse_datetime
from infogami.utils import delegate
from infogami.utils.view import public
from openlibrary import accounts
from openlibrary.accounts.model import OpenLibraryAccount, parse_s3_cookie
from openlibrary.core import (
    app_metrics,
    cache,
    lending,
    models,  # noqa: F401 side effects may be needed
)
from openlibrary.core.jinja import render_jinja_template
from openlibrary.fastapi.models import JS_CALLBACK_RE
from openlibrary.i18n import gettext as _
from openlibrary.plugins.openlibrary import home_member
from openlibrary.plugins.upstream.utils import is_safe_redirect
from openlibrary.utils import dateutil, extract_numeric_id_from_olid
from openlibrary.utils.request_context import req_context, site

if TYPE_CHECKING:
    from openlibrary.fastapi.shared.utils import FlashType

logger = logging.getLogger("openlibrary.borrow")

# ######### Constants

lending_library_subject = "Lending library"
in_library_subject = "In library"
lending_subjects = {lending_library_subject, in_library_subject}

# Max loans a user can have at once
user_max_loans = 5

# When we generate a loan offer (.acsm) for a user we assume that the loan has occurred.
# Once the loan fulfillment inside Digital Editions the book status server will know
# the loan has occurred.  We allow this timeout so that we don't delete the OL loan
# record before fulfillment because we can't find it in the book status server.
# $$$ If a user borrows an ACS4 book and immediately returns book loan will show as
#     "not yet downloaded" for the duration of the timeout.
#     BookReader loan status is always current.
loan_fulfillment_timeout_seconds = 60 * 5

# How long the auth token given to the BookReader should last.  After the auth token
# expires the BookReader will not be able to access the book.  The BookReader polls
# OL periodically to get fresh tokens.
BOOKREADER_AUTH_SECONDS = dateutil.MINUTE_SECS * 10
READER_AUTH_SECONDS = dateutil.MINUTE_SECS * 2

# Base URL for BookReader
try:
    bookreader_host = config.bookreader_host  # type: ignore[attr-defined]
except AttributeError:
    bookreader_host = "archive.org"

bookreader_stream_base = f"https://{bookreader_host}/stream"


# ######### Page Handlers


def ia_unavailable_message() -> str:
    return _("We couldn't reach the Internet Archive's lending service. Please try again in a few minutes.")


class BorrowParams(BaseModel):
    model_config = {"populate_by_name": True}

    action: Literal["borrow", "read", "locate", "return", "join-waitinglist", "leave-waitinglist", "browse"] = "borrow"
    format: str | None = None
    # web.input()/query param name is "_autoReadAloud" (matches the URL param
    # BookReader itself uses); aliased here so the Python-side name doesn't
    # start with an underscore.
    auto_read_aloud: str | None = Field(default=None, validation_alias="_autoReadAloud")
    q: str = ""
    redirect: str = ""


@dataclass
class BorrowRedirect:
    """A redirect outcome of handle_borrow_async(). The actual redirect, flash
    message, and cookie side effects are performed by the FastAPI route.
    """

    url: str
    permanent: bool = False  # False -> 303 See Other, True -> 301 Moved Permanently
    flash: tuple[FlashType, str] | None = None  # (type, message), e.g. ("error", "...")
    clear_login_cookie: bool = False


@dataclass
class BorrowNotFound:
    pass


BorrowOutcome = BorrowRedirect | BorrowNotFound | str  # str = rendered interstitial HTML


async def _record_read_history(user, edition):
    if not user or not edition:
        return
    from openlibrary.core.models import User
    from openlibrary.core.read_history import ReadHistory

    # If user preferences disable read history tracking, do not record
    if isinstance(user, User):
        track = user.preferences().get("track_read_history", "yes")
        if track != "yes":
            return

    username = None
    if hasattr(user, "key") and user.key:
        username = user.key.split("/")[-1]
    elif isinstance(user, dict) and "key" in user:
        username = user["key"].split("/")[-1]

    if not username:
        return

    work_key = None
    if getattr(edition, "works", None):
        first_work = edition.works[0]
        work_key = getattr(first_work, "key", None) or (first_work.get("key") if isinstance(first_work, dict) else None)
    elif getattr(edition, "get", None) and (works := edition.get("works")):
        first_work = works[0]
        work_key = getattr(first_work, "key", None) or (first_work.get("key") if isinstance(first_work, dict) else None)

    work_id = extract_numeric_id_from_olid(work_key) if work_key else None
    edition_id = extract_numeric_id_from_olid(getattr(edition, "key", None))

    if work_id:
        try:
            await ReadHistory.add(
                username=username,
                work_id=int(work_id),
                edition_id=int(edition_id) if edition_id else None,
            )
        except Exception:
            logger.exception("Failed to record read history for user %s", username)


async def handle_borrow_async(key: str, i: BorrowParams, *, s3_cookie: str | None, is_post: bool = False) -> BorrowOutcome:  # noqa: C901, PLR0911, PLR0912, PLR0915
    """Shared /borrow logic for the FastAPI routes.

    Returns an outcome object rather than performing the redirect/flash/
    cookie side effects itself, since those differ by framework -- except
    the interstitial render, which has no such side effect to bridge, so
    it's rendered directly here. The route wraps it in the site shell.

    :param s3_cookie: Required, not read here: callers must read it on
        their own real thread before this may hop onto AsyncBridge's
        background thread, where web.ctx isn't populated.
    :param is_post: Whether the request was a POST. The state-changing
        actions run only on POST; see the guard below.
    """
    action = i.action
    edition = site.get().get(key)
    if not edition:
        return BorrowNotFound()

    # Returning a loan or joining/leaving a waiting list changes state, so these
    # actions must never run on a GET. Auth cookies are SameSite=Lax, so a
    # browser attaches them to a top-level cross-site navigation (a link or a
    # redirect); requiring POST is the other half of that CSRF defense, since a
    # forged cross-site POST arrives without the cookies. The read flow
    # (borrow/browse/read/locate) stays reachable on GET. A rejected GET is
    # inert and bounces to the edition page, like BatchImportApprove.GET does.
    # See GHSA-f6c7-fpxc-7r63; the templates already submit these as POST forms.
    if action in ("return", "join-waitinglist", "leave-waitinglist") and not is_post:
        return BorrowRedirect(edition.url())

    from openlibrary.book_providers import get_book_provider

    if action == "locate":
        return BorrowRedirect(edition.get_worldcat_url())

    # Direct to the first web book if at least one is available.
    if (
        action in ["borrow", "read"]
        and (provider := get_book_provider(edition))
        and provider.short_name != "ia"
        and (acquisitions := provider.get_acquisitions(edition))
        # `borrow` as well as `open-access`: a provider that lends its own
        # copies sends the patron to its own sign-in. `sample` too: a "Preview"
        # web link is read on the provider's site (#12345). Falling through
        # reaches `get_bookreader_stream_url(edition.ocaid)`, and on a non-IA
        # edition `ocaid` is infogami's `Nothing`, whose `__radd__` returns the
        # left operand -- so that path yields a bare `archive.org/stream/`
        # instead of raising.
        and acquisitions[0].access in ("open-access", "borrow", "sample")
    ):
        app_metrics.reader_handoff(provider.short_name, acquisitions[0].access)
        if action == "read":
            await _record_read_history(accounts.get_current_user(), edition)
        url = acquisitions[0].url
        raw_name = acquisitions[0].provider_name or ""
        display_name = raw_name.replace("_", " ").title()
        if acquisitions[0].access == "borrow":
            # Borrowed *through* Open Library, so no interstitial: that screen
            # warns the patron they are leaving for a third party, and the next
            # page here is an openlibrary.org route. A node with no configured
            # credentials returns None and keeps the interstitial below, since
            # that one really is a handoff to the node's own sign-in.
            from openlibrary.plugins.upstream import lenny

            if mediated := lenny.mediated_borrow(key):
                return BorrowRedirect(mediated)

        book_provider = Markup("<strong>") + escape(display_name) + Markup("</strong>") if raw_name else Markup("")
        return render_jinja_template(
            "interstitial.html.jinja",
            url=url,
            book_provider=book_provider,
            wait=5,
        )

    archive_url = get_bookreader_stream_url(edition.ocaid) + "?ref=ol"
    if i.auto_read_aloud is not None:
        archive_url += "&_autoReadAloud=show"

    if i.q:
        _q = urllib.parse.quote(i.q, safe="")
        return BorrowRedirect(archive_url + "#page/-/mode/2up/search/%s" % _q)

    # Make a call to availability v2 update the subjects according
    # to result if `open`, redirect to bookreader
    response = await lending.get_availability_async("identifier", [edition.ocaid])
    availability = response.get(edition.ocaid)
    if availability and availability["status"] == "open":
        app_metrics.reader_handoff("ia", "open_access")
        if action == "read":
            await _record_read_history(accounts.get_current_user(), edition)
        return BorrowRedirect(archive_url)

    error_redirect = archive_url

    # Only same-site paths; anything else lands on the edition page.
    edition_redirect = i.redirect if is_safe_redirect(i.redirect) else edition.url()

    user = accounts.get_current_user()

    if user:
        account = OpenLibraryAccount.get_by_email(user.email)
        ia_itemname = account.itemname if account else None
        s3_keys = parse_s3_cookie(s3_cookie)
        await cache.in_shared_cache(lambda: lending.get_cached_loans_of_user.cache_delete_by_args(user.key))
        await cache.in_shared_cache(lambda: home_member.invalidate_cache(user.key.split("/")[-1]))  # the home page shows those loans
    if not user or not ia_itemname or not s3_keys:
        return_path = f"{edition_redirect}/borrow?action={action}"
        redirect_url = f"/account/login?redirect={urllib.parse.quote(return_path, safe='')}"
        if i.auto_read_aloud is not None:
            redirect_url += "&_autoReadAloud=" + i.auto_read_aloud
        return BorrowRedirect(redirect_url, clear_login_cookie=True)

    try:
        if action == "return":
            with contextlib.suppress(lending.PatronAccessException):
                await lending.s3_loan_api_async(s3_keys, ocaid=edition.ocaid, action="return_loan")

            title = edition.title or _("this book")

            flash: tuple[FlashType, str]
            if await user.has_borrowed_async(edition):
                app_metrics.loan_return("failed")
                flash = ("error", _("Unable to return %s. Please try again later or contact info@archive.org.") % title)
            else:
                app_metrics.loan_return("returned")
                flash = ("success", _("%s has been returned.") % title)
            return BorrowRedirect(edition_redirect, flash=flash)
        elif action in ("join-waitinglist", "leave-waitinglist"):
            await cache.in_shared_cache(lambda: lending.get_cached_user_waiting_loans.cache_delete_by_args(user.key))
            return await _change_waitlist(action, edition, s3_keys, edition_redirect)

        loans: list[lending.Loan] | None = None
        new_loan = False
        if action in ("borrow", "browse"):
            loans = await lending.get_loans_of_user_async(user.key)
            if not any(loan["ocaid"] == edition.ocaid for loan in loans):
                borrow_access = await user_can_borrow_edition_async(edition, ia_itemname=ia_itemname, loan_count=len(loans))

                if not (s3_keys and borrow_access):
                    app_metrics.loan_request(None, "unavailable")
                    return BorrowRedirect(error_redirect)

                try:
                    loan_response = await lending.s3_loan_api_async(s3_keys, ocaid=edition.ocaid, action="%s_book" % borrow_access)
                    app_metrics.loan_request(borrow_access, "started")
                except lending.PatronAccessException:
                    app_metrics.loan_request(borrow_access, "refused")
                    return BorrowRedirect(
                        key,
                        flash=(
                            "error",
                            _("Your account has hit a lending limit. Please try again later or contact info@archive.org."),
                        ),
                    )
                if new_loan := lending.loan_api_confirmed(loan_response):
                    # The lookup above cached the loans as they were before this one.
                    await cache.in_shared_cache(lambda: lending.get_cached_loans_of_user.cache_delete_by_args(user.key))
                else:
                    # Unconfirmed, so look for the loan below.
                    loans = None

        if action in ("borrow", "browse", "read"):
            bookPath = "/stream/" + edition.ocaid
            if i.auto_read_aloud is not None:
                bookPath += "?_autoReadAloud=show"

            if loans is None:
                loans = await lending.get_loans_of_user_async(user.key)
            # By ocaid, as the held-loan check above does: when several editions share an ocaid, loan["book"] names only one of them.
            if new_loan or any(loan["ocaid"] == edition.ocaid for loan in loans):
                if action == "read":
                    await _record_read_history(user, edition)
                return BorrowRedirect(
                    make_bookreader_auth_link(
                        lending.get_loan_key(edition.ocaid),
                        edition.ocaid,
                        bookPath,
                        ia_userid=ia_itemname,
                    )
                )
    except httpx2.HTTPError:
        logger.exception("archive.org lending call failed during %s of %s", action, key)
        if action in ("borrow", "browse", "read"):
            # archive.org's own book page can still borrow and open the book when only its lending API is failing.
            return BorrowRedirect(error_redirect)
        return BorrowRedirect(edition_redirect, flash=("error", ia_unavailable_message()))

    # Action not recognized
    return BorrowRedirect(error_redirect)


async def _change_waitlist(action: Literal["join-waitinglist", "leave-waitinglist"], edition, s3_keys: dict, edition_redirect: str) -> BorrowRedirect:
    join = action == "join-waitinglist"
    try:
        await lending.s3_loan_api_async(s3_keys, ocaid=edition.ocaid, action="join_waitlist" if join else "leave_waitlist")
    except lending.PatronAccessException:
        app_metrics.waitlist_change("join" if join else "leave", "refused")
        title = edition.title or _("this book")
        return BorrowRedirect(
            edition_redirect,
            flash=("error", _("Unable to update the waiting list for %s. Please try again later or contact info@archive.org.") % title),
        )
    app_metrics.waitlist_change("join" if join else "leave", "ok")
    # 303, not 301: this is the result of a POST, so the redirect is
    # per-request and must not be cached against the borrow URL.
    return BorrowRedirect(edition_redirect)


# Handler for /books/{bookid}/{title}/_borrow_status
class borrow_status(delegate.page):
    path = "(/books/.*)/_borrow_status"

    def GET(self, key):

        i = web.input(callback=None)
        if i.callback and not JS_CALLBACK_RE.match(i.callback):
            raise web.badrequest("Invalid callback")

        edition = site.get().get(key)

        if not edition:
            raise web.notfound()

        available_formats = [loan["resource_type"] for loan in edition.get_available_loans()]
        loan_available = len(available_formats) > 0
        subjects = set()

        for work in edition.get("works", []):
            for subject in work.get_subjects():
                if subject in lending_subjects:
                    subjects.add(subject)

        output = {
            "id": key,
            "loan_available": loan_available,
            "available_formats": available_formats,
            "lending_subjects": list(subjects),
        }

        output_text = json.dumps(output)

        content_type = "application/json"
        if i.callback:
            content_type = "text/javascript"
            output_text = f"{i.callback} ( {output_text} );"
            web.header("X-Content-Type-Options", "nosniff")

        return delegate.RawText(output_text, content_type=content_type)


class ia_loan_status(delegate.page):
    path = r"/ia_loan_status/(.*)"

    def GET(self, itemid):
        d = get_borrow_status(itemid)
        return delegate.RawText(json.dumps(d), content_type="application/json")


def get_borrow_status(itemid):
    """Returns borrow status for this IA identifier."""
    loan = lending.get_loan(itemid)
    has_loan = bool(loan)

    edition_keys = site.get().things({"type": "/type/edition", "ocaid": itemid})
    editions = site.get().get_many(edition_keys)
    has_waitinglist = editions and any(e.get_waitinglist_size() > 0 for e in editions)

    return web.storage(
        {
            "identifier": itemid,
            "checkedout": has_loan or has_waitinglist,
            "has_loan": has_loan,
            "has_waitinglist": has_waitinglist,
        }
    )


@public
def datetime_from_isoformat(expiry):
    """Returns datetime object, or None"""
    return None if expiry is None else parse_datetime(expiry)


@public
def datetime_from_utc_timestamp(seconds):
    return datetime.fromtimestamp(seconds, UTC).replace(tzinfo=None)


def get_bookreader_stream_url(itemid: str) -> str:
    return bookreader_stream_base + "/" + itemid


# ######### Helper Functions


async def user_can_borrow_edition_async(edition, *, ia_itemname: str, loan_count: int) -> Literal["borrow", "browse", False]:
    """Returns the type of borrow for which patron is eligible, favoring
    "browse" over "borrow" where available, otherwise return False if
    patron is not eligible.

    :param ia_itemname: the patron's archive.org itemname
    :param loan_count: how many loans the patron holds now
    """
    lending_st = await lending.get_groundtruth_availability_async(edition.ocaid, {})

    book_is_lendable = lending_st.get("is_lendable", False)
    book_is_waitlistable = lending_st.get("available_to_waitlist", False)
    user_is_below_loan_limit = loan_count < user_max_loans

    if book_is_lendable:
        if req_context.get().print_disabled:
            return "borrow"
        elif user_is_below_loan_limit:
            if lending_st.get("available_to_browse"):
                return "browse"
            elif lending_st.get("available_to_borrow") or (book_is_waitlistable and await is_users_turn_to_borrow_async(ia_itemname, edition.ocaid)):
                return "borrow"
    return False


async def is_users_turn_to_borrow_async(ia_itemname: str, ocaid: str) -> bool:
    """If this user is waiting on this edition, it can only borrowed if
    user is the user is the first in the waiting list.
    """
    waiting_loans = await lending.ia_lending_api.query_async(userid=ia_itemname, identifier=ocaid) or []
    return bool(waiting_loans) and waiting_loans[0].get("status") == "available" and waiting_loans[0].get("position") == 1


def is_admin() -> bool:
    """Returns True if the current user is in admin usergroup."""
    user = accounts.get_current_user()
    return user is not None and user.key in [m.key for m in site.get().get("/usergroup/admin").members]


def ia_hash(token_data: str) -> str:
    try:
        access_key = config.ia_access_secret.encode("utf-8")  # type: ignore[attr-defined]
    except AttributeError:
        raise RuntimeError("config value config.ia_access_secret is not present -- check your config")
    return hmac.new(access_key, token_data.encode("utf-8"), hashlib.md5).hexdigest()


def make_ia_token(item_id: str, expiry_seconds: int) -> str:
    """Make a key that allows a client to access the item on archive.org for the number of
    seconds from now.
    """
    # $timestamp = $time+600; //access granted for ten minutes
    # $hmac = hash_hmac('md5', "{$id}-{$timestamp}", configGetValue('ol-loan-secret'));
    # return "{$timestamp}-{$hmac}";

    timestamp = int(time.time() + expiry_seconds)
    token_data = "%s-%d" % (item_id, timestamp)
    token = "%d-%s" % (timestamp, ia_hash(token_data))
    return token


def make_bookreader_auth_link(loan_key, item_id, book_path, ia_userid=None) -> str:
    """
    Generate a link to BookReaderAuth.php that starts the BookReader
    with the information to initiate reading a borrowed book
    """
    base_url = config.get("bookreader_url") or f"https://{bookreader_host}"
    auth_link = f"{base_url}/bookreader/BookReaderAuth.php?"
    params = {
        "uuid": loan_key,
        "token": make_ia_token(item_id, BOOKREADER_AUTH_SECONDS),
        "id": item_id,
        "bookPath": book_path,
        "iaUserId": ia_userid,
        "iaAuthToken": make_ia_token(ia_userid, READER_AUTH_SECONDS),
    }
    return auth_link + urllib.parse.urlencode(params)


lending.setup(config)
