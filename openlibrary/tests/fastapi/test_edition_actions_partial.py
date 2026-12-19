"""Tests for GET /partials/EditionActions.json: what a reader can do with one edition."""

from unittest.mock import patch

import pytest
import web

URL = "/partials/EditionActions.json"
ARCHIVE = "openlibrary.core.lending.get_availability"


class FakeEdition(web.storage):
    """The parts of an Edition the endpoint reads."""

    @property
    def wp_citation_fields(self):
        return {"author": "Jane Austen", "date": None, "title": "Emma"}

    def get_isbn13(self):
        return self.get("isbn_13")

    def get_isbn10(self):
        return self.get("isbn_10")

    def get_authors(self):
        return [web.storage(name="Jane Austen")]


class FakeUser:
    key = "/people/testuser"

    def __init__(self, loan=None, waiting=None, super_librarian=False):
        self.loan, self.waiting, self.super_librarian = loan, waiting, super_librarian

    def get_loan_for(self, ocaid, use_cache=False):
        return self.loan

    def get_user_waiting_loans(self, ocaid=None, use_cache=False):
        return self.waiting

    def is_printdisabled(self):
        return False

    def is_super_librarian_or_higher(self):
        return self.super_librarian


@pytest.fixture
def get_actions(fastapi_client):
    def get(edition_fields=None, availability=None, user=None, open_fields=()):
        fields = {"ocaid": "emma", "identifiers": {}, "providers": [], **(edition_fields or {})}
        edition = FakeEdition(key="/books/OL1M", type=web.storage(key="/type/edition"), title="Emma", works=["a work"], **fields)
        with (
            patch("openlibrary.fastapi.partials.site") as site,
            patch("openlibrary.fastapi.partials.get_current_user", return_value=user),
            patch(ARCHIVE, return_value={"emma": {"identifier": "emma", **(availability or {})}}),
            patch("openlibrary.plugins.upstream.edition_actions.site"),
            patch("openlibrary.plugins.upstream.edition_actions.book_page.open_fields", return_value=list(open_fields)),
        ):
            site.get.return_value.get.return_value = edition
            response = fastapi_client.get(URL, params={"edition_id": "OL1M"})
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "private, no-store"
        return response.json()

    return get


BORROWABLE = {"is_lendable": True, "available_to_borrow": True}
WAITLISTED = {"is_lendable": True, "available_to_waitlist": True, "num_waitlist": "3"}


def test_visitor_can_borrow_and_cite_but_not_edit(get_actions):
    actions = get_actions(availability=BORROWABLE)
    assert actions["access"] == {"kind": "borrow", "href": "/borrow/ia/emma?ref=ol", "provider": None, "loan": None, "waitlist": None}
    assert actions["citation"] == "{{cite book|author=Jane Austen |title=Emma}}"
    assert actions["fill"] == {}
    assert actions["can_sync_ocaid"] is False


def test_a_loan_can_be_read_and_returned(get_actions):
    loan = {"userid": "ol:testuser", "expiry": "2026-12-16T18:05:00"}
    access = get_actions(availability=BORROWABLE, user=FakeUser(loan=loan))["access"]
    assert access["kind"] == "read"
    assert access["loan"] == {"return_url": "/borrow/ia/emma", "expiry": "2026-12-16T18:05:00Z"}


@pytest.mark.parametrize(
    ("waiting", "expected"),
    [
        (None, {"position": None, "size": 3}),
        ({"status": "waiting", "position": 2, "wl_size": 4}, {"position": 2, "size": 4}),
    ],
)
def test_waitlist_gives_the_line_and_the_readers_place_in_it(get_actions, waiting, expected):
    access = get_actions(availability=WAITLISTED, user=FakeUser(waiting=waiting))["access"]
    assert access["kind"] is None
    assert access["waitlist"] == {"url": "/borrow/ia/emma", **expected}


def test_all_copies_out_with_no_waitlist(get_actions):
    access = get_actions(availability={"is_lendable": True})["access"]
    assert access["kind"] == "checked_out"


@pytest.mark.parametrize(
    ("identifiers", "kind", "provider"),
    [({"standard_ebooks": ["jane-austen/emma"]}, "read", "Standard Ebooks"), ({"librivox": ["253"]}, "listen", "LibriVox")],
)
def test_partner_copies_open_on_the_partners_site(get_actions, identifiers, kind, provider):
    access = get_actions({"ocaid": None, "identifiers": identifiers})["access"]
    assert (access["kind"], access["provider"]) == (kind, provider)
    assert access["href"] == "/books/OL1M/-/borrow?action=read"


def test_an_edition_with_nothing_to_open(get_actions):
    access = get_actions({"ocaid": None})["access"]
    assert access == {"kind": None, "href": None, "provider": None, "loan": None, "waitlist": None}


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        (
            {"isbn_13": "9780241980354", "isbn_10": "0241980356"},
            {
                "betterworldbooks": "https://www.betterworldbooks.com/product/detail/9780241980354",
                "amazon": "https://www.amazon.com/dp/0241980356/?tag=amazon-code",
                "bookshop-org": "https://bookshop.org/a/bookshop-org-code/9780241980354",
            },
        ),
        (
            {"identifiers": {"amazon": ["B00I78Q9N4"]}},
            {
                "betterworldbooks": "https://www.betterworldbooks.com/search/results?q=Emma+Jane+Austen",
                "amazon": "https://www.amazon.com/dp/B00I78Q9N4/?tag=amazon-code",
                "bookshop-org": "https://bookshop.org/beta-search?keywords=Emma+Jane+Austen&affiliate=bookshop-org-code",
            },
        ),
    ],
)
def test_shop_links_carry_the_affiliate_codes(get_actions, fields, expected):
    with patch("openlibrary.plugins.openlibrary.partials.affiliate_id", side_effect=lambda shop: f"{shop}-code"):
        assert get_actions(fields)["shops"] == expected


def test_signed_in_reader_can_fill_the_open_fields(get_actions):
    actions = get_actions(user=FakeUser(super_librarian=True), open_fields=["publishers"])
    assert list(actions["fill"]) == ["publishers"]
    assert actions["can_sync_ocaid"] is True


def test_unknown_edition_is_404_and_a_work_is_422(fastapi_client):
    with patch("openlibrary.fastapi.partials.site") as site:
        site.get.return_value.get.return_value = None
        assert fastapi_client.get(URL, params={"edition_id": "OL1M"}).status_code == 404
    assert fastapi_client.get(URL, params={"edition_id": "OL1W"}).status_code == 422
