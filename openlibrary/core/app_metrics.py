"""Prometheus counters for what patrons do: borrowing, logging in, the human check and so on.

Each labelled counter has a helper below whose labels take values from a fixed list (a ``Literal``), so a
counter's series stay few and known ahead. Every combination is created at import, so a dashboard sees
zero, not no data, for something that hasn't happened yet.

The web servers' ``/metrics`` serve these. A process nobody scrapes, such as a script, can call the
helpers too; its counts are dropped. Scheduled jobs report through ``openlibrary.utils.job_metrics``.
"""

from __future__ import annotations

import itertools
from typing import Literal, get_args

from prometheus_client import Counter

from openlibrary.utils import request_context

LoanType = Literal["borrow", "browse"]
LoanOutcome = Literal["started", "refused", "unavailable"]
ReturnOutcome = Literal["returned", "failed"]
WaitlistAction = Literal["join", "leave"]
WaitlistOutcome = Literal["ok", "refused"]
LendingAction = Literal["borrow", "browse", "read", "locate", "return", "join_waitlist", "leave_waitlist"]
LoginVia = Literal["password", "email_verification"]
LinkAction = Literal["link", "unlink"]
LinkReason = Literal["auto_link", "auto_create", "relink", "admin", "migration"]
VerificationOutcome = Literal["ok", "failed"]
SafeModeState = Literal["on", "off"]
AnonymizeOutcome = Literal[
    "anonymized",
    "no_linked_account",
    "ia_auth_failed",
    "ia_auth_unavailable",
    "itemname_mismatch",
    "lookup_failed",
    "anonymize_failed",
]
BulkTagPage = Literal["search", "book"]
BulkTagAction = Literal["add", "remove"]

LOAN_REQUESTS = Counter(
    "ol_loan_requests_total",
    "Borrow and browse requests from logged-in patrons with a linked archive.org account. loan_type is the loan "
    "offered, which is browse whenever the book can be browsed, whichever button the patron clicked; "
    'outcome="unavailable" when no loan was offered.',
    ("loan_type", "outcome"),
)
LOAN_RETURNS = Counter("ol_loan_returns_total", "Book returns requested on Open Library.", ("outcome",))
WAITLIST_CHANGES = Counter("ol_waitlist_changes_total", "Requests to join or leave a book's waiting list.", ("action", "outcome"))
LENDING_IA_ERRORS = Counter(
    "ol_lending_ia_errors_total",
    "Borrow-page actions that failed because an archive.org lending call failed.",
    ("action",),
)
READER_HANDOFFS = Counter(
    "ol_reader_handoffs_total",
    "Read clicks sent on to read the book elsewhere: archive.org for open-access books, or a partner's site.",
    ("provider", "access", "visitor"),
)
LOGINS = Counter("ol_account_logins_total", "Patrons logged in, by how.", ("via",))
IA_ACCOUNT_LINK_CHANGES = Counter(
    "ol_ia_account_link_changes_total",
    "Open Library accounts linked to or unlinked from an archive.org account.",
    ("action", "reason"),
)
ACCOUNTS_CREATED_ON_IA_LOGIN = Counter(
    "ol_accounts_created_on_ia_login_total",
    "Open Library accounts created on an archive.org account's first login.",
)
EMAIL_VERIFICATIONS = Counter("ol_account_email_verifications_total", "Visits to the link in a signup email.", ("outcome",))
SAFE_MODE_CHANGES = Counter("ol_account_safe_mode_changes_total", "Patrons turning safe mode on or off.", ("state",))
ANONYMIZE_REQUESTS = Counter(
    "ol_account_anonymize_requests_total",
    "Requests from archive.org to anonymize the Open Library account of a deleted archive.org account, "
    "past the signature check. Test-mode requests that succeed are not counted.",
    ("outcome",),
)
ANONYMIZE_LEGACY_MESSAGES = Counter(
    "ol_account_anonymize_legacy_messages_total",
    "Anonymize requests whose signed message names no archive.org account.",
)
HUMAN_CHECK_CHALLENGES = Counter("ol_human_check_challenges_total", "Human-check challenge pages served.")
HUMAN_CHECK_COOKIES_ISSUED = Counter(
    "ol_human_check_cookies_issued_total",
    "vf cookies issued by POST /verify_human. Nothing is checked first, so this can exceed the challenges.",
)
HUMAN_CHECK_INVALID_COOKIES = Counter(
    "ol_human_check_invalid_cookies_total",
    "Requests sent back to the human check because their vf or session cookie failed its signature check: forged, or stale or signed with another key.",
    ("cookie",),
)
BULK_TAG_REQUESTS = Counter("ol_bulk_tag_requests_total", "Bulk subject-tagging requests.", ("page",))
BULK_TAG_SUBJECT_CHANGES = Counter(
    "ol_bulk_tag_subject_changes_total",
    "Subjects added to or removed from works by bulk tagging, one per subject per work.",
    ("page", "action"),
)
IA_AVAILABILITY_SERVICE_ERRORS = Counter(
    "ol_ia_availability_service_errors_total",
    "archive.org availability API answers that reported an error. Failed HTTP calls are in ol_backend_call_seconds.",
)


def _precreate(counter: Counter, *label_values: tuple[str, ...]) -> None:
    for combination in itertools.product(*label_values):
        counter.labels(*combination)


_precreate(LOAN_REQUESTS, get_args(LoanType), ("started", "refused"))
LOAN_REQUESTS.labels("none", "unavailable")
_precreate(LOAN_RETURNS, get_args(ReturnOutcome))
_precreate(WAITLIST_CHANGES, get_args(WaitlistAction), get_args(WaitlistOutcome))
_precreate(LENDING_IA_ERRORS, get_args(LendingAction))
_precreate(LOGINS, get_args(LoginVia))
_precreate(IA_ACCOUNT_LINK_CHANGES, ("link",), get_args(LinkReason))
_precreate(IA_ACCOUNT_LINK_CHANGES, ("unlink",), ("relink", "admin"))
_precreate(EMAIL_VERIFICATIONS, get_args(VerificationOutcome))
_precreate(SAFE_MODE_CHANGES, get_args(SafeModeState))
_precreate(ANONYMIZE_REQUESTS, get_args(AnonymizeOutcome))
_precreate(HUMAN_CHECK_INVALID_COOKIES, ("vf", "session"))
_precreate(BULK_TAG_REQUESTS, get_args(BulkTagPage))
_precreate(BULK_TAG_SUBJECT_CHANGES, get_args(BulkTagPage), get_args(BulkTagAction))


def loan_request(loan_type: LoanType | None, outcome: LoanOutcome) -> None:
    """A borrow or browse request. ``loan_type`` None means no loan was offered (``outcome`` unavailable)."""
    LOAN_REQUESTS.labels(loan_type or "none", outcome).inc()


def loan_return(outcome: ReturnOutcome) -> None:
    LOAN_RETURNS.labels(outcome).inc()


def waitlist_change(action: WaitlistAction, outcome: WaitlistOutcome) -> None:
    WAITLIST_CHANGES.labels(action, outcome).inc()


def lending_ia_error(action: str) -> None:
    """``action`` is a ``BorrowParams.action``, such as ``join-waitinglist``."""
    LENDING_IA_ERRORS.labels(action.replace("-waitinglist", "_waitlist")).inc()


def reader_handoff(provider: str, access: str) -> None:
    """A read click sent to ``provider``'s reader (its ``short_name``), ``access`` being an acquisition's access."""
    visitor = request_context.visitor.get()
    label = visitor.label if visitor else "anonymous"
    # Librarians are folded into logged_in: whether a request is a librarian's is only known once the page header
    # has rendered, after a borrow redirect is decided.
    READER_HANDOFFS.labels(provider, access.replace("-", "_"), "logged_in" if label == "librarian" else label).inc()


def login(via: LoginVia) -> None:
    LOGINS.labels(via).inc()


def ia_account_link_change(action: LinkAction, reason: LinkReason) -> None:
    IA_ACCOUNT_LINK_CHANGES.labels(action, reason).inc()


def email_verification(outcome: VerificationOutcome) -> None:
    EMAIL_VERIFICATIONS.labels(outcome).inc()


def safe_mode_change(state: SafeModeState) -> None:
    SAFE_MODE_CHANGES.labels(state).inc()


def anonymize_request(outcome: AnonymizeOutcome) -> None:
    ANONYMIZE_REQUESTS.labels(outcome).inc()


def bulk_tag_request(page: BulkTagPage, added: int, removed: int) -> None:
    """A bulk-tagging request that added ``added`` and removed ``removed`` subjects across its works."""
    BULK_TAG_REQUESTS.labels(page).inc()
    BULK_TAG_SUBJECT_CHANGES.labels(page, "add").inc(added)
    BULK_TAG_SUBJECT_CHANGES.labels(page, "remove").inc(removed)
