"""
Tests of the mock's endpoints. conftest.py says how to run them.

Each test hits mockservices with the exact wire format the real OL client
code sends (see openlibrary/accounts/model.py, openlibrary/core/lending.py),
not just what's convenient to construct.
"""

import json
import socket
import time
from datetime import datetime, timedelta
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
import requests

# One (status, browse, borrow, waitlist, printdisabled) per kind of book in availability.go,
# in the same order. A missing one is a button state that can't be previewed in dev.
OPEN = ("open", False, False, False, False)
BROWSE_OR_BORROW = ("borrow_available", True, True, False, True)
BORROW_ONLY = ("borrow_available", False, True, False, True)
WAITLIST = ("borrow_unavailable", False, False, True, True)
CHECKED_OUT = ("borrow_unavailable", False, False, False, True)
PREVIEW_ONLY = ("private", False, False, False, False)
PRINT_DISABLED = ("private", False, False, False, True)
UNKNOWN = ("error", None, None, None, None)
KINDS = [OPEN, BROWSE_OR_BORROW, BORROW_ONLY, WAITLIST, CHECKED_OUT, PREVIEW_ONLY, PRINT_DISABLED, UNKNOWN]

LOANS = "/services/loans/loan/"

# Every field archive.org sends, taken from its responses
BULK_FIELDS = {
    "status",
    "available_to_browse",
    "available_to_borrow",
    "available_to_waitlist",
    "is_printdisabled",
    "is_readable",
    "is_lendable",
    "is_previewable",
    "identifier",
    "isbn",
    "oclc",
    "openlibrary_work",
    "openlibrary_edition",
    "last_loan_date",
    "num_waitlist",
    "last_waitlist_date",
}
GROUNDTRUTH_FIELDS = {
    "is_lendable",
    "is_printdisabled",
    "is_readable",
    "is_login_required",
    "max_lendable_copies",
    "available_lendable_copies",
    "max_browsable_copies",
    "available_browsable_copies",
    "max_borrowable_copies",
    "available_borrowable_copies",
    "users_on_waitlist",
    "last_waitlist",
    "copies_reserved_for_waitlist",
    "upgradable_browses",
    "active_browses",
    "last_browse",
    "next_browse_expiration",
    "active_borrows",
    "last_borrow",
    "next_borrow_expiration",
    "orphaned_acs_loans",
    "available_to_browse",
    "available_to_borrow",
    "available_to_waitlist",
    "user_is_printdisabled",
    "user_loan_count",
    "user_at_max_loans",
    "user_has_browsed",
    "user_has_borrowed",
    "user_loan_record",
    "user_on_waitlist",
    "user_can_claim_waitlist",
    "user_has_acs_borrowed",
}


@pytest.fixture(scope="module", autouse=True)
def _use_mock(mock_url):
    global MOCK_URL
    MOCK_URL = mock_url


def _get(path, **kwargs):
    return requests.get(f"{MOCK_URL}{path}", timeout=5, **kwargs)


def _post(path, **kwargs):
    return requests.post(f"{MOCK_URL}{path}", timeout=5, **kwargs)


def _bulk(identifier):
    return _get("/services/availability/", params={"identifier": identifier}).json()["responses"][identifier]


def _groundtruth(identifier, **kwargs):
    return _post(LOANS, params={"action": "availability", "identifier": identifier}, **kwargs).json()["lending_status"]


def _loan_action(action, identifier, user):
    resp = _post(LOANS, params={"action": action, "identifier": identifier}, data={"userid": user})
    assert resp.status_code == 200


def _kind(availability):
    fields = ("status", "available_to_browse", "available_to_borrow", "available_to_waitlist", "is_printdisabled")
    return tuple(availability[field] for field in fields)


def _new_book(kind):
    """An identifier of the given kind that no other test uses."""
    return next(book for book in (f"book-{uuid4().hex}" for _ in range(1000)) if _kind(_bulk(book)) == kind)


def _changes(**params):
    return _get(LOANS, params={"action": "changes", **params})


def test_health():
    resp = _get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "service": "ol-mockservices"}


class TestXauthn:
    """InternetArchiveAccount.xauth() sends `op` as a query param and the
    payload as a JSON body, and reads `success` from the response — every
    test here matches that wire format exactly."""

    def test_authenticate_succeeds_with_password(self):
        resp = _post(
            "/services/xauthn/",
            params={"op": "authenticate"},
            json={"email": "test@example.com", "password": "test"},
        )
        body = resp.json()
        assert resp.status_code == 200
        assert body["success"] is True
        assert body["values"]["token"]
        assert body["values"]["email"] == "test@example.com"
        # Every dev login resolves to the seeded admin account.
        assert body["values"]["screenname"] == "openlibrary"

    def test_authenticate_fails_without_password(self):
        resp = _post(
            "/services/xauthn/",
            params={"op": "authenticate"},
            json={"email": "test@example.com"},
        )
        body = resp.json()
        assert body["success"] is False
        assert body["values"]["reason"]

    def test_authenticate_fails_with_sentinel_bad_password(self):
        resp = _post(
            "/services/xauthn/",
            params={"op": "authenticate"},
            json={"email": "test@example.com", "password": "bad_password"},
        )
        body = resp.json()
        assert body["success"] is False
        assert body["values"]["reason"] == "bad_password"

    def test_info(self):
        resp = _post("/services/xauthn/", params={"op": "info"}, json={})
        body = resp.json()
        assert body["success"] is True
        assert "email" in body["values"]

    def test_issue_otp(self):
        resp = _post("/services/xauthn/", params={"op": "issue_otp"}, json={"email": "test@example.com"})
        assert resp.json()["success"] is True

    def test_redeem_otp_correct_code(self):
        # xauth("redeem_otp", ..., password=otp) sends the OTP in the "password" field
        resp = _post(
            "/services/xauthn/",
            params={"op": "redeem_otp"},
            json={"email": "test@example.com", "password": "123456"},
        )
        body = resp.json()
        assert body["success"] is True
        assert body["values"]["token"]

    def test_redeem_otp_wrong_code(self):
        resp = _post(
            "/services/xauthn/",
            params={"op": "redeem_otp"},
            json={"email": "test@example.com", "password": "000000"},
        )
        assert resp.json()["success"] is False

    def test_issue_key(self):
        resp = _post("/services/xauthn/", params={"op": "issue_key"}, json={"key_type": "s3"})
        body = resp.json()
        assert body["success"] is True
        assert body["s3"]["access"]
        assert body["s3"]["secret"]

    def test_missing_op_returns_422(self):
        assert _post("/services/xauthn/", json={}).status_code == 422

    def test_unknown_op_returns_400(self):
        resp = _post("/services/xauthn/", params={"op": "bogus"}, json={})
        assert resp.status_code == 400
        assert resp.json()["success"] is False


class TestS3Auth:
    def test_authorized(self):
        resp = _get("/services/s3auth/", headers={"Authorization": "LOW foo:foo"})
        assert resp.json()["authorized"] is True

    def test_unauthorized(self):
        for headers in ({}, {"Authorization": "LOW wrong:keys"}):
            resp = _get("/services/s3auth/", headers=headers)
            assert resp.status_code == 200
            assert resp.json()["authorized"] is False


class TestLoansLifecycle:
    def test_loan_query_empty_by_default(self):
        resp = _post("/services/loans/loan/", json={"method": "loan.query", "userid": "@test_user_empty"})
        assert resp.status_code == 200
        assert resp.json() == {"result": []}

    def test_borrow_and_query_and_return_lifecycle(self):
        user = "@test_patron_1"
        book_id = "testbook123"

        # 1. Borrow book
        borrow_resp = _post(
            "/services/loans/loan/",
            data={"action": "borrow_book", "identifier": book_id, "userid": user},
        )
        assert borrow_resp.status_code == 200
        borrow_data = borrow_resp.json()
        # lending.loan_api_confirmed() looks for this
        assert borrow_data["success"] is True
        assert borrow_data["result"]["loan"]["identifier"] == book_id
        assert borrow_data["result"]["loan"]["userid"] == user

        # 2. Query active loans
        query_resp = _post(
            "/services/loans/loan/",
            json={"method": "loan.query", "userid": user},
        )
        assert query_resp.status_code == 200
        active_loans = query_resp.json().get("result", [])
        assert any(loan["identifier"] == book_id for loan in active_loans)

        # Asked without a patron, who has the book
        holders = _post("/services/loans/loan/", json={"method": "loan.query", "identifier": book_id}).json()["result"]
        assert [(loan["userid"], loan["fulfilled"]) for loan in holders] == [(user, True)]

        # 3. Return book
        return_resp = _post(
            "/services/loans/loan/",
            data={"action": "return_loan", "identifier": book_id, "userid": user},
        )
        assert return_resp.status_code == 200
        assert return_resp.json().get("status") == "ok"

        # 4. Query active loans again - should be empty
        query_resp2 = _post(
            "/services/loans/loan/",
            json={"method": "loan.query", "userid": user},
        )
        assert query_resp2.status_code == 200
        assert not any(loan["identifier"] == book_id for loan in query_resp2.json().get("result", []))

        # 5. Query user borrow history
        history_resp = _post(
            "/services/loans/loan/",
            data={"action": "user_borrow_history", "userid": user},
        )
        assert history_resp.status_code == 200
        history_items = history_resp.json().get("history", {}).get("items", [])
        assert any(item["identifier"] == book_id for item in history_items)

    def test_browse_is_an_hour_and_borrow_is_two_weeks(self):
        """The loan expiry is patron-visible (macros.FormatExpiry), so browse
        and borrow must not report the same period -- otherwise a dev previewing
        the browse flow sees a 14-day expiry that IA would never return."""
        periods = {}
        for action in ("browse_book", "borrow_book"):
            loan = _post(
                "/services/loans/loan/",
                data={"action": action, "identifier": f"period_{action}", "userid": "@period_user"},
            ).json()["result"]["loan"]
            created = datetime.strptime(loan["created"], "%Y-%m-%d %H:%M:%S")
            until = datetime.strptime(loan["until"], "%Y-%m-%d %H:%M:%S")
            periods[action] = until - created

        assert periods["browse_book"] == timedelta(hours=1)
        assert periods["borrow_book"] == timedelta(days=14)

    def test_wrong_keys_are_refused(self):
        keys = {"access": "wrong", "secret": "keys"}
        resp = _post(LOANS, params={"action": "borrow_book", "identifier": "wrongkeysbook"}, data=keys)
        assert resp.status_code == 401
        assert _post(LOANS, json={"method": "loan.query", "identifier": "wrongkeysbook"}).json()["result"] == []


class TestAvailability:
    def test_availability_get(self):
        resp = _get("/services/availability/", params={"identifier": "book1,book2"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert "book1" in body["responses"]
        assert "book2" in body["responses"]
        assert "status" in body["responses"]["book1"]

    def test_availability_post_json(self):
        resp = _post("/services/availability/", json={"identifier": ["bookA", "bookB"]})
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert "bookA" in body["responses"]
        assert "bookB" in body["responses"]

    def test_availability_deterministic_results(self):
        resp1 = _get("/services/availability/", params={"identifier": "fixed_book_id"})
        resp2 = _get("/services/availability/", params={"identifier": "fixed_book_id"})
        assert resp1.json()["responses"]["fixed_book_id"] == resp2.json()["responses"]["fixed_book_id"]

    def test_every_kind_of_book_is_reachable(self):
        books = [f"sweep_{i}" for i in range(400)]
        responses = _post("/services/availability/", json={"identifier": books}).json()["responses"]
        assert {_kind(responses[book]) for book in books} == set(KINDS)

    @pytest.mark.parametrize("kind", KINDS)
    def test_fields_match_archive_org(self, kind):
        availability = _bulk(_new_book(kind))
        assert set(availability) - {"error_message"} == BULK_FIELDS
        assert isinstance(availability["num_waitlist"], str | None)
        assert availability["is_previewable"] is (kind != UNKNOWN)
        assert availability.get("error_message") == ("not found" if kind == UNKNOWN else None)

    def test_missing_identifier(self):
        resp = _get("/services/availability/")
        assert resp.status_code == 404
        assert resp.json()["error"].startswith("Missing identifier")


class TestGroundtruthAvailability:
    """The loans API's own report of a book, which decides whether someone can borrow it."""

    @pytest.mark.parametrize("kind", [kind for kind in KINDS if kind != UNKNOWN])
    def test_agrees_with_the_availability_api(self, kind):
        book = _new_book(kind)
        bulk, groundtruth = _bulk(book), _groundtruth(book)
        assert set(groundtruth) == GROUNDTRUTH_FIELDS
        for field in BULK_FIELDS & GROUNDTRUTH_FIELDS:
            assert bulk[field] == groundtruth[field], field
        assert int(bulk["num_waitlist"]) == groundtruth["users_on_waitlist"]

    def test_unknown_book(self):
        resp = _post(LOANS, params={"action": "availability", "identifier": _new_book(UNKNOWN)})
        assert resp.status_code == 400
        assert resp.json() == {"error": "The supplied identifier does not exist on Archive.org."}


class TestLoansChangeAvailability:
    def test_book_runs_out_and_comes_back(self):
        book = _new_book(BROWSE_OR_BORROW)

        _loan_action("borrow_book", book, "@first")
        # The copy left can only be browsed
        assert _kind(_bulk(book)) == ("borrow_available", True, False, True, True)

        _loan_action("browse_book", book, "@second")
        assert _kind(_bulk(book)) == WAITLIST
        status = _groundtruth(book)
        assert (status["active_borrows"], status["active_browses"], status["available_lendable_copies"]) == (1, 1, 0)

        _loan_action("return_loan", book, "@first")
        _loan_action("return_loan", book, "@second")
        assert _kind(_bulk(book)) == BROWSE_OR_BORROW

    def test_borrowing_the_same_book_again_uses_one_copy(self):
        book = _new_book(BROWSE_OR_BORROW)
        _loan_action("browse_book", book, "@again")
        _loan_action("browse_book", book, "@again")
        assert _groundtruth(book)["available_lendable_copies"] == 1
        events = [row["event_type"] for row in _changes(after_uid=1).json()["rows"] if row["identifier"] == book]
        assert events == ["browse", "return_browse", "browse"]

    def test_groundtruth_knows_the_patron(self):
        book = _new_book(BROWSE_OR_BORROW)
        _loan_action("browse_book", book, "@reader")
        reader = _groundtruth(book, data={"userid": "@reader"})
        other = _groundtruth(book, data={"userid": "@someone_else"})
        assert (reader["user_has_browsed"], reader["user_has_borrowed"], reader["user_loan_count"]) == (True, False, 1)
        assert (other["user_has_browsed"], other["user_loan_count"]) == (False, 0)

    def test_joining_the_waitlist_lengthens_it(self):
        book = _new_book(WAITLIST)
        before = int(_bulk(book)["num_waitlist"])
        _loan_action("join_waitlist", book, "@waiting")
        assert _bulk(book)["num_waitlist"] == str(before + 1)
        assert _groundtruth(book, data={"userid": "@waiting"})["user_on_waitlist"] is True
        entry = _post(LOANS, json={"method": "waitinglist.query", "identifier": book, "userid": "@waiting"}).json()["result"][0]
        assert (entry["position"], entry["wl_size"]) == (before + 1, before + 1)


class TestLoanChangesFeed:
    """archive.org's log of loans made and returned, by everyone."""

    def test_rows_are_in_uid_order(self):
        body = _changes(after_uid=1).json()
        uids = [row["uid"] for row in body["rows"]]
        assert body["status"] == "OK"
        assert uids
        assert uids == sorted(set(uids))
        assert body["latest_uid"] >= uids[-1]

    def test_pages_do_not_overlap(self):
        first = _changes(after_uid=1, limit=2).json()["rows"]
        second = _changes(after_uid=first[-1]["uid"], limit=2).json()["rows"]
        assert len(first) == len(second) == 2
        assert second[0]["uid"] > first[-1]["uid"]

    def test_nothing_new(self):
        body = _changes(after_uid=10**9).json()
        assert body["rows"] == []
        assert body["latest_uid"] > 0

    def test_limit(self):
        assert _changes(after_uid=1, limit=0).json()["rows"] == []
        for ignored in ("-1", "abc"):
            assert len(_changes(after_uid=1, limit=ignored).json()["rows"]) > 100

    @pytest.mark.parametrize("params", [{}, {"after_uid": 0}, {"after_uid": "abc"}])
    def test_needs_a_starting_point(self, params):
        resp = _changes(**params)
        assert resp.status_code == 400
        assert resp.json()["status"] == "ERROR"

    @pytest.mark.parametrize("params", [{}, {"action": "bogus"}])
    def test_unknown_action(self, params):
        resp = _get(LOANS, params=params)
        assert resp.status_code == 400
        assert "invalid_action" in resp.json()["error"]

    def test_records_loans_made_on_the_site(self):
        start = _changes(after_uid=1, limit=0).json()["latest_uid"]
        books = {"browse": _new_book(BROWSE_OR_BORROW), "borrow": _new_book(BROWSE_OR_BORROW)}
        for action, book in books.items():
            _loan_action(f"{action}_book", book, "@feed_reader")
            _loan_action("return_loan", book, "@feed_reader")

        rows = [row for row in _changes(after_uid=start).json()["rows"] if row["identifier"] in books.values()]
        assert [(row["event_type"], row["identifier"]) for row in rows] == [
            ("browse", books["browse"]),
            ("return_browse", books["browse"]),
            ("borrow", books["borrow"]),
            ("return", books["borrow"]),
        ]
        assert {row["username"] for row in rows} == {"@feed_reader"}
        assert rows[0]["loan_id"] == rows[1]["loan_id"] != rows[2]["loan_id"]
        assert [json.loads(row["extra"])["type"] for row in rows[::2]] == ["SESSION_LOAN", "NORMAL_LOAN"]

    def test_made_up_loans_are_all_returned(self):
        """Otherwise the feed would say a book is out while the availability API says it isn't."""
        out = set()
        for row in _changes(after_uid=1).json()["rows"]:
            if row["username"] != "@dummy":
                continue
            if row["event_type"].startswith("return"):
                out.discard(row["loan_id"])
            else:
                out.add(row["loan_id"])
        assert out == set()


def test_a_client_that_stops_reading_does_not_block_others(mock_url):
    address = urlsplit(mock_url)
    with socket.socket() as stalled:
        # A small buffer, so the unread responses fill it and the mock has to wait
        stalled.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        stalled.connect((address.hostname, address.port))
        stalled.sendall(b"GET /services/loans/loan/?action=changes&after_uid=1 HTTP/1.1\r\nHost: mock\r\n\r\n" * 50)
        time.sleep(0.5)
        assert _post("/services/loans/loan/", json={"method": "loan.query"}).status_code == 200


class TestMatomoMock:
    def test_rejects_unimplemented_methods(self):
        resp = _post("/matomo/index.php", data={"method": "SitesManager.getAllSites", "token_auth": "t"})
        assert resp.json()["result"] == "error"
