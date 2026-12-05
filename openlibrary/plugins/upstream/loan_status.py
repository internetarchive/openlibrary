"""The data behind macros/LoanStatus.html.jinja: a book's read/borrow call to action.

The template used to look all of this up itself; building it here keeps the
lending and loan lookups out of Jinja and lets the FastAPI page pass its own
request's user instead of reading web.ctx.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from markupsafe import Markup

from openlibrary.book_providers import ProviderReadButton, get_book_provider
from openlibrary.core.lending import ReadButtonState, get_lending_state, get_read_button_state
from openlibrary.i18n import gettext as _

if TYPE_CHECKING:
    from openlibrary.accounts.model import User

IA_BUTTON_STATES = ("borrowed", "open", "printdisabled", "borrowable")
PREVIEW_STATES = (*IA_BUTTON_STATES, "waitlist", "checkedout", "preview_only")

# What the call to action is: an Internet Archive read/borrow button, a partner's
# button, the waitlist form, a link to the book's page, a library lookup, or a status.
type Cta = Literal["ia_button", "partner", "waitlist", "learn_more", "worldcat", "checked_out", "not_in_library"]


@dataclass(frozen=True)
class LoanStatus:
    """What the template needs, with every lookup already done."""

    learn_more_url: str
    availability: dict
    ocaid: str | None
    signed_in: bool
    # data-* attributes that let a signed-out patron finish joining the waitlist after logging in
    join_waitlist_attrs: dict[str, str]
    lending_state: str
    cta: Cta | None
    show_preview: bool
    show_return_form: bool
    # The patron's place on the waitlist, or None when they aren't on it
    waitlist_position: int | None
    # People on the waitlist: its full length for a patron on it, otherwise the readers already in line
    waitlist_size: int | None
    # The book page's waitlist button gets a menu with a library lookup
    waitlist_menu: bool
    provider_button: ProviderReadButton | None
    ia_button: ReadButtonState | None
    borrow_link: str
    loan_expiry: str | None
    edition_key: str | None
    is_book_page: bool
    analytics_override: str | None
    cta_size: str
    debug: bool
    redirect_to: str
    waiting_loan_secs: float
    get_loan_secs: float
    total_secs: float

    def track(self, action: str) -> Markup:
        """The data-ol-link-track attribute for a click on `action`."""
        name = self.analytics_override.replace("{action}", action) if self.analytics_override else f"CTAClick|{action}"
        return Markup('data-ol-link-track="%s"') % name


def build_loan_status(
    doc: Any,
    *,
    user: User | None,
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
) -> LoanStatus:
    """Resolve what the read/borrow button needs for `doc`, once per render.

    `user` is passed in so the caller decides where it comes from: web.py's
    request globals, or the FastAPI page's dependencies.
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

    provider_button = None
    if lending_state == "partner" and (book_provider := get_book_provider(doc)):
        provider_button = book_provider.read_button_context(doc, check_loan_status=check_loan_status and is_edition)

    ia_button = None
    if lending_state in IA_BUTTON_STATES:
        borrow, printdisabled = lending_state == "borrowable", False
        if lending_state == "printdisabled":
            borrow = bool(availability.get("is_printdisabled"))
            printdisabled = not (availability.get("available_to_borrow") or availability.get("available_to_browse"))
        ia_button = get_read_button_state(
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

    show_preview = is_book_page and lending_state in PREVIEW_STATES
    if lending_state == "printdisabled":
        show_preview = is_book_page and bool(availability.get("is_printdisabled") or availability.get("is_lendable"))

    return LoanStatus(
        learn_more_url=work_key or key,
        availability=availability,
        ocaid=ocaid,
        signed_in=bool(user),
        join_waitlist_attrs={"data-action": _("Join Waitlist"), "data-title": book_title or "", "data-type": "book"},
        lending_state=lending_state,
        cta=_cta(lending_state, is_book_page=is_book_page, edition_key=edition_key, has_partner_button=provider_button is not None),
        show_preview=show_preview,
        show_return_form=is_book_page and lending_state == "borrowed",
        waitlist_position=waiting_loan["position"] if waiting_loan else None,
        waitlist_size=waiting_loan["wl_size"] if waiting_loan else availability.get("users_on_waitlist") or availability.get("num_waitlist"),
        waitlist_menu=bool(is_book_page and edition_key),
        provider_button=provider_button,
        ia_button=ia_button,
        borrow_link=borrow_link,
        loan_expiry=user_loan["expiry"] if user_loan else None,
        edition_key=edition_key,
        is_book_page=is_book_page,
        analytics_override=analytics_override,
        cta_size=cta_size,
        debug=debug,
        redirect_to=redirect_to,
        waiting_loan_secs=waiting_loan_secs,
        get_loan_secs=get_loan_secs,
        total_secs=time.time() - started,
    )


def _cta(lending_state: str, *, is_book_page: bool, edition_key: str | None, has_partner_button: bool) -> Cta | None:
    """Off the book page a book always ends in a button; one that can't be read here links to its page."""
    if lending_state in IA_BUTTON_STATES:
        return "ia_button"
    if lending_state == "partner":
        # A provider with no readable acquisition gets no button at all, not the fallbacks below.
        return "partner" if has_partner_button else None
    if lending_state == "waitlist":
        return "waitlist"
    if not is_book_page:
        return "learn_more"
    if edition_key:
        return "worldcat"
    if lending_state == "checkedout":
        return "checked_out"
    if lending_state == "preview_only":
        return None
    return "not_in_library"
