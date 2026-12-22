"""What the reader can do with one edition, as JSON for the prototype book page (BookPageNext).

The page picks the edition to show in the browser, so it asks for each one here
instead of having it rendered. The answers come from the same places as the current
book page's: LoanStatus, build_stores, wp_citation_fields and the Tasks fields.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

from openlibrary.contribute import book_page
from openlibrary.contribute.field_guides import get_field_guides
from openlibrary.core.helpers import datetimestr_utc
from openlibrary.plugins.openlibrary.partials import AffiliateStoreBuildContext, build_stores
from openlibrary.plugins.upstream.loan_status import LoanStatus
from openlibrary.utils.request_context import site

if TYPE_CHECKING:
    from datetime import datetime

    from openlibrary.accounts.model import User
    from openlibrary.book_providers import ProviderReadButton

type AccessKind = Literal["read", "borrow", "listen", "preview", "special", "checked_out"]

PARTNER_KINDS: dict[str, AccessKind] = {"borrow": "borrow", "sample": "preview"}


class Waitlist(BaseModel):
    url: str
    # The reader's place in line; None when they are not on the waitlist
    position: int | None
    size: int


class Loan(BaseModel):
    return_url: str
    expiry: str | None


class EditionAccess(BaseModel):
    """The edition's one call to action. `kind` is None when it can't be opened; `waitlist` is set when it can be waited for."""

    kind: AccessKind | None = None
    href: str | None = None
    # The site a partner's copy opens on, e.g. "Standard Ebooks"
    provider: str | None = None
    loan: Loan | None = None
    waitlist: Waitlist | None = None


class EditionActions(BaseModel):
    access: EditionAccess
    # Each shop's link to this edition, with the Archive's affiliate codes, by AffiliateStore.key
    shops: dict[str, str]
    # The {{cite book}} template for Wikipedia
    citation: str
    # The empty fields this reader can fill in, each with its button's accessible name
    fill: dict[str, str]
    can_sync_ocaid: bool


def describe_access(status: LoanStatus) -> EditionAccess:
    """A LoanStatus as the one call to action it would render."""
    if button := status.ia_button:
        kind: AccessKind = "special" if button.analytics_action == "PrintDisabled" else button.action
        loan = _loan(status.borrow_link, status.loan_expiry) if status.show_return_form else None
        return EditionAccess(kind=kind, href=button.stream_url, loan=loan)
    if status.provider_button:
        return _describe_partner(status.provider_button, status.edition_key)
    if status.cta == "waitlist":
        return EditionAccess(waitlist=Waitlist(url=status.borrow_link, position=status.waitlist_position, size=status.waitlist_size or 0))
    return EditionAccess(kind="checked_out" if status.show_checked_out_note else None)


def _loan(return_url: str, expiry: datetime | None) -> Loan:
    return Loan(return_url=return_url, expiry=datetimestr_utc(expiry) if expiry else None)


def _describe_partner(button: ProviderReadButton, edition_key: str | None) -> EditionAccess:
    if button.provider_loan:
        loan = _loan(button.return_url, button.loan_expiry) if button.return_url else None
        return EditionAccess(kind="read", href=button.read_url, provider=button.provider_name, loan=loan)
    acquisition = button.acquisition
    kind: AccessKind = PARTNER_KINDS.get(acquisition.access, "listen" if acquisition.format == "audio" else "read")
    action = "borrow" if kind == "borrow" else "read"
    return EditionAccess(kind=kind, href=f"/books/{edition_key}/-/borrow?action={action}", provider=button.provider_name)


def shop_links(edition: Any) -> dict[str, str]:
    amazon_ids = (edition.identifiers or {}).get("amazon")
    authors = edition.get_authors()
    stores = build_stores(
        AffiliateStoreBuildContext(
            title=edition.title or "",
            isbn=edition.get_isbn13() or None,
            asin=amazon_ids[0] if amazon_ids else edition.get_isbn10() or None,
            bwb_metadata=None,
            amz_metadata=None,
            author=(authors[0].name or None) if authors else None,
        )
    )
    return {store.key: store.link for store in stores}


def wikipedia_citation(edition: Any) -> str:
    if not edition.works:
        return ""
    fields = " |".join(f"{name}={value}" for name, value in edition.wp_citation_fields.items() if value)
    return f"{{{{cite book|{fields}}}}}"


def build(edition: Any, user: User | None) -> EditionActions:
    """
    :param edition: the Edition, with its `availability` already attached.
    :param user: the reader; None for a visitor.
    """
    status = LoanStatus.build(edition, user=user, is_book_page=True, check_loan_status=bool(user))
    guides = get_field_guides()
    return EditionActions(
        access=describe_access(status),
        shops=shop_links(edition),
        citation=wikipedia_citation(edition),
        fill={field: guides[field].action for field in book_page.open_fields(edition, site.get(), user.key)} if user else {},
        can_sync_ocaid=bool(user and user.is_super_librarian_or_higher()),
    )
