"""LoanStatus.build decides a book's call to action; LoanStatus.html.jinja renders it."""

from datetime import datetime
from typing import get_args
from unittest.mock import MagicMock

import pytest
from bs4 import BeautifulSoup

from openlibrary.book_providers import Acquisition, ProviderReadButton
from openlibrary.core.jinja import render_jinja_macro
from openlibrary.plugins.upstream import loan_status
from openlibrary.plugins.upstream.loan_status import Cta, LoanStatus, _cta


@pytest.fixture(autouse=True)
def env(render_template, request_context_fixture):
    request_context_fixture(lang="en")


def _edition(**availability):
    return {"key": "/books/OL1M", "title": "A Book", "ocaid": "abook00", "availability": availability}


def _work():
    return {"key": "/works/OL1W", "title": "A Work", "availability": {}}


def _render(status, **presentation) -> BeautifulSoup:
    return BeautifulSoup(render_jinja_macro("LoanStatus.html.jinja", "loan_status", status=status, **presentation), "lxml")


@pytest.mark.parametrize(
    ("lending_state", "is_book_page", "edition_key", "has_partner_button", "expected"),
    [
        ("borrowed", False, None, False, "ia_button"),
        ("open", True, "OL1M", False, "ia_button"),
        ("printdisabled", False, None, False, "ia_button"),
        ("borrowable", False, None, False, "ia_button"),
        ("partner", False, "OL1M", True, "partner"),
        ("partner", False, None, True, "learn_more"),
        ("partner", True, None, True, None),
        ("partner", True, "OL1M", False, None),
        ("waitlist", False, None, False, "waitlist"),
        ("preview_only", False, "OL1M", False, "learn_more"),
        ("checkedout", False, None, False, "learn_more"),
        ("preview_only", True, "OL1M", False, "worldcat"),
        ("checkedout", True, "OL1M", False, "worldcat"),
        ("checkedout", True, None, False, "checked_out"),
        ("preview_only", True, None, False, None),
        ("unavailable", True, None, False, "not_in_library"),
    ],
)
def test_cta(lending_state, is_book_page, edition_key, has_partner_button, expected):
    assert _cta(lending_state, is_book_page=is_book_page, edition_key=edition_key, has_partner_button=has_partner_button) == expected


CTA_EXAMPLES = {
    "ia_button": {"doc": _edition(), "lending_state": "borrowable"},
    "partner": {"doc": _edition(), "lending_state": "partner"},
    "waitlist": {"doc": _edition(), "lending_state": "waitlist"},
    "learn_more": {"doc": _edition(), "lending_state": "preview_only"},
    "worldcat": {"doc": _edition(), "lending_state": "preview_only", "is_book_page": True},
    "checked_out": {"doc": _work(), "lending_state": "checkedout", "is_book_page": True},
    "not_in_library": {"doc": _work(), "lending_state": "unavailable", "is_book_page": True},
}

# What each call to action draws, and the tracking name of its click
CTA_MARKUP = {
    "ia_button": ("a.cta-btn--borrow", "CTAClick|Borrow"),
    "partner": ("a.cta-btn--read", "CTAClick|Read"),
    "waitlist": ("form.join-waitlist button", "CTAClick|JoinWaitlist"),
    "learn_more": ('ol-button[href="/books/OL1M"]', "CTAClick|LearnMore"),
    "worldcat": ('ol-button[href="/books/OL1M/-/borrow?action=locate"]', "CTAClick|Locate"),
    "checked_out": ("p.waitinglist-message", None),
    "not_in_library": ("p.waitinglist-message", None),
}


def _partner_button(monkeypatch):
    acquisition = Acquisition(access="open-access", format="web", price=None, url="https://www.gutenberg.org/ebooks/1")
    button = ProviderReadButton(acquisition, "Project Gutenberg", None)
    monkeypatch.setattr(loan_status, "get_book_provider", lambda doc: MagicMock(read_button_context=MagicMock(return_value=button)))


@pytest.mark.parametrize("cta", get_args(Cta.__value__))
def test_every_cta_renders(cta, monkeypatch):
    _partner_button(monkeypatch)
    example = CTA_EXAMPLES[cta]
    selector, track_name = CTA_MARKUP[cta]

    status = LoanStatus.build(example["doc"], user=None, lending_state=example["lending_state"], is_book_page=example.get("is_book_page", False))

    assert status.cta == cta
    element = _render(status).select_one(selector)
    assert element is not None
    assert element.get("data-ol-link-track") == track_name


@pytest.mark.parametrize("cta", ["ia_button", "partner", "waitlist", "learn_more"])
def test_a_carousels_tracking_name_replaces_the_default(cta, monkeypatch):
    _partner_button(monkeypatch)
    example = CTA_EXAMPLES[cta]
    status = LoanStatus.build(example["doc"], user=None, lending_state=example["lending_state"])

    element = _render(status, track="BookCarousel|{action}Click|t").select_one(CTA_MARKUP[cta][0])

    assert element["data-ol-link-track"] == CTA_MARKUP[cta][1].replace("CTAClick|", "BookCarousel|") + "Click|t"


def test_a_visitor_is_not_looked_up_again(monkeypatch):
    """The caller passes the reader it looked up; None is a visitor, not a reason to look again."""
    monkeypatch.setattr("openlibrary.accounts.get_current_user", lambda: pytest.fail("looked the reader up"))
    doc = {"key": "/books/OL1M", "title": "A Book", "ocaid": "abook00", "availability": {"is_lendable": True, "available_to_borrow": True}}

    assert LoanStatus.build(doc, user=None).cta == "ia_button"


@pytest.mark.parametrize(
    ("template", "macro_name", "argument"),
    [
        ("BookPreview.html.jinja", "book_preview", "ocaid"),
        ("PreviewSearchInside.html.jinja", "preview_search_inside", "ocaid"),
        ("CheckWorldcat.html.jinja", "check_worldcat", "edition_key"),
    ],
)
def test_a_button_without_its_scan_or_edition_renders_nothing(template, macro_name, argument):
    assert render_jinja_macro(template, macro_name, **{argument: None}).strip() == ""


def test_a_partner_book_without_a_readable_acquisition_gets_no_button(monkeypatch):
    """Not the Learn More or library lookup a book with nothing to read here would get."""
    monkeypatch.setattr(loan_status, "get_book_provider", lambda doc: MagicMock(read_button_context=MagicMock(return_value=None)))
    status = LoanStatus.build(_edition(), user=None, lending_state="partner")

    assert render_jinja_macro("LoanStatus.html.jinja", "loan_status", status=status).strip() == ""


def test_a_borrowed_book_on_the_book_page_renders_its_return_form():
    doc = _edition()
    doc["loan"] = {"expiry": "2026-10-01T00:00:00", "userid": "ol:patron"}
    status = LoanStatus.build(doc, user=None, lending_state="borrowed", is_book_page=True)

    soup = _render(status, redirect_to="/books/OL1M")

    form = soup.select_one("form.return-form")
    assert form is not None
    assert form["action"] == "/borrow/ia/abook00"
    assert form.find("input", attrs={"name": "redirect"})["value"] == "/books/OL1M"
    assert form.find("time")["datetime"] == "2026-10-01T00:00:00Z"


def test_a_signed_out_patron_joins_the_waitlist_through_login():
    status = LoanStatus.build(_edition(users_on_waitlist=4), user=None, lending_state="waitlist", is_book_page=True)

    soup = _render(status)

    button = soup.select_one("form.join-waitlist button")
    assert "js-login-intent" in button["class"]
    assert button["data-action"] == "Join Waitlist"
    assert button["data-title"] == "A Book"
    assert soup.select_one("form.join-waitlist .cta-dropper") is not None
    assert "Readers in line: 4" in soup.get_text()


def test_the_book_page_leaves_a_readers_own_loan_to_the_browser():
    """The server renders the button everyone sees and never asks archive.org for the reader's loans;
    my-loan.js swaps in one of these templates if the reader has the book out or is in line."""
    user = MagicMock()
    status = LoanStatus.build(_edition(users_on_waitlist=4), user=user, lending_state="waitlist", check_loan_status=True, is_book_page=True)

    soup = _render(status)

    user.get_loan_for.assert_not_called()
    user.get_user_waiting_loans.assert_not_called()
    assert soup.select_one("form.join-waitlist") is not None
    borrowed, waiting = (
        BeautifulSoup(soup.select_one(f'template[data-ol-my-loan="abook00"][data-ol-my-loan-state="{state}"]').decode_contents(), "lxml")
        for state in ("borrowed", "waiting")
    )
    assert borrowed.select_one("form.return-form") is not None
    assert "Read" in borrowed.get_text()
    assert waiting.select_one("form.leave-waitlist") is not None
    assert waiting.select_one(".waitinglist-message").get_text(strip=True) == ""
    assert waiting.select_one(".cta-dropper a.cta-btn--borrow")["href"] == "/borrow/ia/abook00?ref=ol"
    assert soup.select_one("template[data-ol-my-loan-end]") is not None


def test_my_loan_js_replaces_the_availability_templates_too():
    """my-loan.js replaces everything from the first my-loan template to data-ol-my-loan-end, so a button
    load-availability.js may still swap in has to sit between them."""
    status = LoanStatus.build(
        _edition(is_lendable=True, available_to_borrow=True, from_ebook_access=True), user=MagicMock(), lending_state="borrowable", is_book_page=True
    )

    templates = [t.attrs for t in _render(status).find_all("template") if t.find_parent("template") is None]

    assert [next(k for k in t if k.startswith("data-ol-")) for t in templates] == [
        "data-ol-my-loan",
        "data-ol-my-loan",
        *["data-ol-load-availability"] * (len(templates) - 3),
        "data-ol-my-loan-end",
    ]
    assert len(templates) > 3


@pytest.mark.parametrize(
    ("signed_in", "is_book_page", "lending_state"),
    [
        (False, True, "borrowable"),
        (True, False, "borrowable"),
        (True, True, "open"),
    ],
)
def test_my_loan_templates_only_where_a_reader_could_hold_the_book(signed_in, is_book_page, lending_state):
    status = LoanStatus.build(_edition(), user=MagicMock() if signed_in else None, lending_state=lending_state, is_book_page=is_book_page)

    assert _render(status).select_one("template[data-ol-my-loan]") is None


def test_off_the_book_page_the_waitlist_button_has_no_menu():
    status = LoanStatus.build(_edition(), user=None, lending_state="waitlist")

    soup = _render(status)

    assert soup.select_one(".cta-dropper") is None
    assert soup.find(class_="waitinglist-message") is None


@pytest.mark.parametrize(
    ("availability", "action", "label"),
    [
        ({"is_printdisabled": True, "available_to_borrow": True}, "borrow", "Borrow"),
        ({"is_printdisabled": True}, "read", "Special Access"),
        ({"available_to_borrow": True}, "read", "Read"),
    ],
)
def test_printdisabled_button(availability, action, label):
    """A print-disabled book borrows like any other when a copy is free, and otherwise offers Special Access."""
    status = LoanStatus.build(_edition(**availability), user=None, lending_state="printdisabled")

    assert (status.ia_button.action, status.ia_button.label) == (action, label)


def test_the_derived_fields_follow_the_lending_state():
    borrowed = LoanStatus.build(_edition(), user=None, lending_state="borrowed", is_book_page=True)
    checked_out = LoanStatus.build(_edition(), user=None, lending_state="checkedout", is_book_page=True)

    assert (borrowed.show_return_form, borrowed.show_checked_out_note, borrowed.borrow_link) == (True, False, "/borrow/ia/abook00")
    assert (checked_out.show_return_form, checked_out.show_checked_out_note) == (False, True)
    assert LoanStatus.build(_edition(), user=None, lending_state="borrowed").show_return_form is False


def test_only_an_edition_on_the_book_page_gets_the_locate_menu():
    assert LoanStatus.build(_edition(), user=None, lending_state="waitlist", is_book_page=True).locate_menu
    assert not LoanStatus.build(_edition(), user=None, lending_state="waitlist").locate_menu
    assert not LoanStatus.build(_work(), user=None, lending_state="waitlist", is_book_page=True).locate_menu


def test_a_loans_expiry_is_parsed_once_in_python():
    doc = _edition()
    doc["loan"] = {"expiry": "2026-10-01T12:30:00"}

    status = LoanStatus.build(doc, user=None, lending_state="borrowed", is_book_page=True)

    assert status.loan_expiry == datetime(2026, 10, 1, 12, 30)


def test_timings_are_kept_only_for_debug():
    assert LoanStatus.build(_edition(), user=None, lending_state="open").timings is None
    assert LoanStatus.build(_edition(), user=None, lending_state="open", debug=True).timings is not None


def test_a_borrow_from_ebook_access_carries_its_waitlist_button():
    """Solr's ebook_access can't tell whether a copy is free, so load-availability.js may swap in the waitlist button."""
    html = _render(LoanStatus.build(_edition(is_lendable=True, available_to_borrow=True, from_ebook_access=True), user=None))
    borrow = html.select_one(".cta-button-group")
    template = borrow.find_next_sibling()
    assert borrow.select_one("a.cta-btn").get_text() == "Borrow"
    assert template.name == "template"
    assert template["data-ol-load-availability"] == "abook00"
    assert template["data-ol-availability"] == "waitlist"
    assert not html.select_one('template[data-ol-availability="specialaccess"]')

    form = template.select_one("form.join-waitlist")
    assert form["method"] == "post"
    assert form["action"] == "/borrow/ia/abook00"
    assert form.select_one("input[name=action]")["value"] == "join-waitinglist"
    button = form.select_one("button.cta-btn")
    assert "js-login-intent" in button["class"]
    assert button["data-ol-link-track"] == "CTAClick|JoinWaitlist"


def test_a_print_disabled_patrons_borrow_from_ebook_access_carries_only_special_access():
    """Print-disabled patrons don't wait in line: with every copy out they read through Special Access, as on the live path."""
    solr = {"is_printdisabled": True, "is_lendable": True, "available_to_borrow": True, "from_ebook_access": True}
    html = _render(LoanStatus.build(_edition(**solr), user=None, lending_state="printdisabled"))
    assert html.select_one(".cta-button-group a.cta-btn").get_text() == "Borrow"
    [template] = html.select("template")
    assert (template["data-ol-load-availability"], template["data-ol-availability"]) == ("abook00", "specialaccess")
    special_access = template.select_one("a.cta-btn")
    assert special_access.string == "Special Access"
    assert special_access["data-ol-link-track"] == "CTAClick|PrintDisabled"


def test_a_print_disabled_patrons_button_from_the_availability_service_has_no_template():
    live = {"is_printdisabled": True, "is_lendable": True, "available_to_borrow": True}
    assert not _render(LoanStatus.build(_edition(**live), user=None, lending_state="printdisabled")).select_one("template")


def test_a_borrow_from_ebook_access_carries_its_checked_out_version():
    """With every copy out and the waitlist closed, a card links to the book's page, as it does from the availability service."""
    html = _render(LoanStatus.build(_edition(is_lendable=True, available_to_borrow=True, from_ebook_access=True), user=None))
    template = html.select_one('template[data-ol-availability="checkedout"]')
    assert template["data-ol-load-availability"] == "abook00"
    assert template.select_one("ol-button")["href"] == "/books/OL1M"
    assert not template.select_one("form")


def test_a_borrow_from_the_availability_service_has_no_waitlist_template():
    html = _render(LoanStatus.build(_edition(is_lendable=True, available_to_borrow=True), user=None))
    assert html.select_one("a.cta-btn")
    assert not html.select_one("template")


def test_the_alternatives_do_not_repeat_the_book_pages_preview_buttons():
    """The swap leaves the Preview buttons outside the templates, so a second set would show up beside them."""
    status = LoanStatus.build(_edition(is_lendable=True, available_to_borrow=True, from_ebook_access=True), user=None, is_book_page=True)

    html = _render(status)

    assert len(html.select(".book-preview-buttons")) == 1
    assert not any(template.select_one(".book-preview-buttons") for template in html.select("template"))
