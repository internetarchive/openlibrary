"""The data behind macros/LoanStatus.html.jinja: a book's read/borrow call to action.

The template used to look all of this up itself; building it here keeps the
lending and loan lookups out of Jinja and lets the FastAPI page pass its own
request's user instead of reading web.ctx.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from openlibrary.book_providers import ReadButtonContext, get_book_provider_by_name
from openlibrary.core.lending import ReadButtonState, get_lending_state, get_read_button_state

if TYPE_CHECKING:
    from openlibrary.accounts.model import User


@dataclass(frozen=True)
class LoanStatusData:
    """What the template needs, with every lookup already done."""

    doc: Any
    work_key: str | None
    availability: dict
    ocaid: str | None
    book_title: str | None
    user: User | None
    lending_state: str
    waiting_loan: dict | None
    read_button: ReadButtonContext | None
    ia_read_button: ReadButtonState | None
    borrow_link: str
    user_loan: dict | None
    edition_key: str | None
    is_book_page: bool
    listen: bool
    analytics_override: str | None
    cta_size: str
    debug: bool
    redirect_to: str
    waiting_loan_secs: float
    get_loan_secs: float
    total_secs: float


def build_loan_status(
    doc: Any,
    *,
    user: User | None,
    book_provider: Any,
    work_key: str | None = None,
    listen: bool = True,
    is_book_page: bool = False,
    check_loan_status: bool = False,
    analytics_override: str | None = None,
    in_carousel: bool = False,
    lending_state: str | None = None,
    cta_size: str = "medium",
    debug: bool = False,
    redirect_to: str = "",
) -> LoanStatusData:
    """Resolve what the read/borrow button needs for `doc`, once per render.

    `user` and `book_provider` are passed in so the caller decides where they
    come from: web.py's request globals, or the FastAPI page's dependencies.
    """
    started = time.time()
    availability = (doc.availability or {}) if hasattr(doc, "availability") else doc.get("availability", {})
    ocaid = doc.get("ocaid") or availability.get("identifier")
    book_title = doc.get("title") if hasattr(doc, "get") else getattr(doc, "title", None)

    if lending_state is None:
        lending_state = get_lending_state(doc, user=user, check_loan_status=check_loan_status)

    waiting_loan_secs = 0.0
    waiting_loan: dict | None = None
    if lending_state == "waitlist":
        started_waiting = time.time()
        if check_loan_status and ocaid and user:
            waiting_loan = user.get_user_waiting_loans(ocaid, use_cache=True)
        waiting_loan_secs = time.time() - started_waiting

    # A patron on the waitlist is waiting on the Internet Archive's copy, so the
    # Internet Archive's button is the one to show.
    if waiting_loan:
        book_provider = get_book_provider_by_name("ia")

    borrow_link = f"/borrow/ia/{ocaid}"

    get_loan_secs = 0.0
    user_loan: dict | None = None
    if lending_state == "borrowed":
        started_loan = time.time()
        user_loan = doc.get("loan")
        if not user_loan and check_loan_status and ocaid and user:
            user_loan = user.get_loan_for(ocaid, use_cache=True)
        get_loan_secs = time.time() - started_loan

    key = doc["key"]
    is_edition = key.split("/")[1] == "books"
    edition_key = key.split("/")[2] if is_edition else None

    read_button = None
    if lending_state == "partner" and book_provider:
        read_button = book_provider.read_button_context(doc, check_loan_status=check_loan_status and is_edition)

    ia_read_button = None
    if lending_state in ("borrowed", "open", "printdisabled", "borrowable"):
        borrow, printdisabled = lending_state == "borrowable", False
        if lending_state == "printdisabled":
            borrow = bool(availability.get("is_printdisabled"))
            printdisabled = not (availability.get("available_to_borrow") or availability.get("available_to_browse"))
        ia_read_button = get_read_button_state(
            ocaid,
            borrow=borrow,
            loan=user_loan,
            printdisabled=printdisabled,
            listen=listen,
            edition_key=edition_key,
            book_title=book_title,
            signed_in=bool(user),
            in_carousel=in_carousel,
        )

    return LoanStatusData(
        doc=doc,
        work_key=work_key,
        availability=availability,
        ocaid=ocaid,
        book_title=book_title,
        user=user,
        lending_state=lending_state,
        waiting_loan=waiting_loan,
        read_button=read_button,
        ia_read_button=ia_read_button,
        borrow_link=borrow_link,
        user_loan=user_loan,
        edition_key=edition_key,
        is_book_page=is_book_page,
        listen=listen,
        analytics_override=analytics_override,
        cta_size=cta_size,
        debug=debug,
        redirect_to=redirect_to,
        waiting_loan_secs=waiting_loan_secs,
        get_loan_secs=get_loan_secs,
        total_secs=time.time() - started,
    )
