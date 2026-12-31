"""The data behind macros/LoanStatus.html.jinja: a book's read/borrow call to action.

`LoanStatus.build` does every lookup, so rendering does none. The reader's own loan and place in line on
archive.org are not among them: on the book page, my-loan.js looks them up after the page renders.
The caller passes the user, so the FastAPI page can use its own request's.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Any, Literal

from openlibrary.book_providers import ProviderReadButton, get_book_provider
from openlibrary.core.lending import ReadButtonState, get_lending_state, get_read_button_state
from openlibrary.i18n import gettext as _
from openlibrary.plugins.upstream.utils import login_intent_attrs

if TYPE_CHECKING:
    from openlibrary.accounts.model import User

IA_BUTTON_STATES = ("borrowed", "open", "printdisabled", "borrowable")
PREVIEW_STATES = (*IA_BUTTON_STATES, "waitlist", "checkedout", "preview_only")
# The states a reader may have the book out or be in line in. A reader's own copy counts as out.
MY_LOAN_STATES = ("borrowable", "printdisabled", "waitlist", "checkedout")

# What the call to action is: an Internet Archive read/borrow button, a partner's
# button, the waitlist form, a link to the book's page, a library lookup, or a status.
type Cta = Literal["ia_button", "partner", "waitlist", "learn_more", "worldcat", "checked_out", "not_in_library"]


@dataclass(frozen=True)
class LoanTimings:
    """How long the lookups took, shown with ?debug."""

    total_secs: float


@dataclass(frozen=True)
class LoanStatus:
    """A book's read/borrow call to action. The fields are its inputs and finished lookups; the properties derive the rest."""

    # The OLID when the doc is an edition; None for a work
    edition_key: str | None
    lending_state: str
    is_book_page: bool
    signed_in: bool
    ocaid: str | None
    book_title: str | None
    availability: dict
    learn_more_url: str
    ia_button: ReadButtonState | None = None
    # A print-disabled patron's button if every copy turns out to be out, when ia_button was built from Solr's ebook_access
    special_access_button: ReadButtonState | None = None
    provider_button: ProviderReadButton | None = None
    # The reader is on the waitlist, and my-loan.js writes in their place
    in_line: bool = False
    loan_expiry: datetime | None = None
    timings: LoanTimings | None = None
    # One that load-availability.js may swap in for the button, leaving the Preview buttons already on the page
    is_alternative: bool = False

    @classmethod
    def build(
        cls,
        doc: Any,
        *,
        user: User | None,
        learn_more_url: str | None = None,
        listen: bool = True,
        is_book_page: bool = False,
        check_loan_status: bool = False,
        in_carousel: bool = False,
        lending_state: str | None = None,
        debug: bool = False,
    ) -> LoanStatus:
        """Do the lookups for `doc`'s call to action.

        :param doc: a Work, an Edition or a Solr dict.
        :param user: the reader, already looked up; None for a visitor, who is not looked up again.
        :param learn_more_url: where Learn More goes instead of `doc`'s own page.
        :param listen: offer Listen in the reading-options menu.
        :param is_book_page: the /works and /books pages, which add the preview, the library lookup and status lines.
        :param check_loan_status: look up the reader's own loan from a partner (Lenny) provider.
        :param in_carousel: a carousel card, which has no room for the reading-options menu.
        :param lending_state: the state when the caller already has it (the book page), so it is not worked out again.
        :param debug: keep how long the lookups took, to print.
        """
        started = time.time()
        availability = (doc.availability or {}) if hasattr(doc, "availability") else doc.get("availability", {})
        ocaid = doc.get("ocaid") or availability.get("identifier")
        book_title = doc.get("title") if hasattr(doc, "get") else getattr(doc, "title", None)
        key = doc["key"]
        edition_key = key.split("/")[2] if key.startswith("/books/") else None

        if lending_state is None:
            lending_state = get_lending_state(doc, user=user, user_known=True)

        # A loan the caller already has, such as My Books' loans shelf.
        user_loan: dict | None = doc.get("loan") if lending_state == "borrowed" else None

        provider_button = None
        if lending_state == "partner" and (book_provider := get_book_provider(doc)):
            provider_button = book_provider.read_button_context(doc, check_loan_status=check_loan_status and edition_key is not None)

        ia_button = special_access_button = None
        if lending_state in IA_BUTTON_STATES:
            borrow, printdisabled = lending_state == "borrowable", False
            if lending_state == "printdisabled":
                borrow = bool(availability.get("is_printdisabled"))
                printdisabled = not (availability.get("available_to_borrow") or availability.get("available_to_browse"))
            button = partial(
                get_read_button_state,
                ocaid,
                borrow=borrow,
                loan=user_loan,
                listen=listen,
                edition_key=edition_key,
                book_title=book_title,
                signed_in=bool(user),
                in_carousel=in_carousel,
            )
            ia_button = button(printdisabled=printdisabled)
            if lending_state == "printdisabled" and not printdisabled and availability.get("from_ebook_access") and availability.get("is_lendable"):
                special_access_button = button(printdisabled=True)

        return cls(
            edition_key=edition_key,
            lending_state=lending_state,
            is_book_page=is_book_page,
            signed_in=bool(user),
            ocaid=ocaid,
            book_title=book_title,
            availability=availability,
            learn_more_url=learn_more_url or key,
            ia_button=ia_button,
            special_access_button=special_access_button,
            provider_button=provider_button,
            loan_expiry=datetime.fromisoformat(user_loan["expiry"]) if user_loan and user_loan.get("expiry") else None,
            timings=LoanTimings(time.time() - started) if debug else None,
        )

    @property
    def cta(self) -> Cta | None:
        return _cta(self.lending_state, is_book_page=self.is_book_page, edition_key=self.edition_key, has_partner_button=self.provider_button is not None)

    @property
    def show_preview(self) -> bool:
        """The book page's Preview and Search inside buttons, for a scan that can be previewed."""
        if not self.ocaid or self.is_alternative:
            return False
        if self.lending_state == "printdisabled":
            return self.is_book_page and bool(self.availability.get("is_printdisabled") or self.availability.get("is_lendable"))
        return self.is_book_page and self.lending_state in PREVIEW_STATES

    @property
    def load_availability(self) -> bool:
        """A Borrow built from Solr's ebook_access, which can't tell whether a copy is free; load-availability.js checks."""
        borrow = self.lending_state == "borrowable" or self.special_access_button is not None
        return borrow and bool(self.ocaid and self.availability.get("from_ebook_access"))

    @property
    def waitlist_status(self) -> LoanStatus:
        """This book's call to action if every copy turns out to be out and its waitlist is open."""
        return replace(self, lending_state="waitlist", ia_button=None, timings=None, is_alternative=True)

    @property
    def special_access_status(self) -> LoanStatus:
        """A print-disabled patron's call to action if every copy turns out to be out."""
        return replace(self, ia_button=self.special_access_button, special_access_button=None, timings=None, is_alternative=True)

    @property
    def checked_out_status(self) -> LoanStatus:
        """This book's call to action if every copy turns out to be out and its waitlist is closed."""
        return replace(self, lending_state="checkedout", ia_button=None, timings=None, is_alternative=True)

    @property
    def load_my_loan(self) -> bool:
        """The book page's button for a signed-in reader, which my-loan.js replaces if they have the book or are in line for it."""
        return self.is_book_page and self.signed_in and bool(self.ocaid) and not self.is_alternative and self.lending_state in MY_LOAN_STATES

    @property
    def my_loan_status(self) -> LoanStatus:
        """The call to action for a reader who has the book out."""
        button = get_read_button_state(self.ocaid, listen=True, edition_key=self.edition_key, book_title=self.book_title, signed_in=True)
        return replace(self, lending_state="borrowed", ia_button=button, special_access_button=None, timings=None, is_alternative=True)

    @property
    def my_place_in_line_status(self) -> LoanStatus:
        """The call to action for a reader on the waitlist; my-loan.js writes in their place in line,
        and keeps the Borrow button only when it's their turn."""
        button = get_read_button_state(self.ocaid, borrow=True, listen=True, edition_key=self.edition_key, book_title=self.book_title, signed_in=True)
        return replace(self, lending_state="waitlist", ia_button=button, special_access_button=None, in_line=True, timings=None, is_alternative=True)

    @property
    def show_return_form(self) -> bool:
        return self.is_book_page and self.lending_state == "borrowed"

    @property
    def show_checked_out_note(self) -> bool:
        return self.lending_state == "checkedout"

    @property
    def borrow_link(self) -> str:
        return f"/borrow/ia/{self.ocaid}"

    @property
    def locate_menu(self) -> bool:
        """The button gets a menu with a library lookup: on the book page, for an edition."""
        return bool(self.is_book_page and self.edition_key)

    @property
    def waitlist_size(self) -> int | None:
        """The readers already in line."""
        return self.availability.get("users_on_waitlist") or self.availability.get("num_waitlist")

    @property
    def join_waitlist_attrs(self) -> dict[str, str]:
        return login_intent_attrs(_("Join Waitlist"), self.book_title)


def _cta(lending_state: str, *, is_book_page: bool, edition_key: str | None, has_partner_button: bool) -> Cta | None:
    """Which call to action a book gets. Off the book page, one that can be read or borrowed here gets its button,
    and one that can't links to its page."""
    if lending_state in IA_BUTTON_STATES:
        return "ia_button"
    if lending_state == "partner":
        # A provider with no readable acquisition gets no button at all, not the fallbacks below.
        if not has_partner_button:
            return None
        if edition_key:
            return "partner"
        # The partner's buttons link through an edition (/books/<OLID>/-/borrow), so a work links to its page.
        return None if is_book_page else "learn_more"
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
