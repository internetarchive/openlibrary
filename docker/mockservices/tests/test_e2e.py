"""
Tests of the mock's endpoints. conftest.py says how to run them.

Each test hits mockservices with the exact wire format the real OL client
code sends (see openlibrary/accounts/model.py, openlibrary/core/lending.py),
not just what's convenient to construct.
"""

import socket
import time
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import pytest
import requests

# One (status, browse, borrow, waitlist) per variant in availability.go. A missing one is a
# button state that can't be previewed in dev.
AVAILABILITY_VARIANTS = {
    ("open", None, None, None),
    ("borrow_available", True, True, None),
    ("borrow_available", False, True, None),
    ("borrow_unavailable", False, False, True),
    ("borrow_unavailable", False, False, False),
    ("preview_only", None, None, None),
    ("printdisabled", None, None, None),
    ("error", None, None, None),
}


@pytest.fixture(scope="module", autouse=True)
def _use_mock(mock_url):
    global MOCK_URL
    MOCK_URL = mock_url


def _get(path, **kwargs):
    return requests.get(f"{MOCK_URL}{path}", timeout=5, **kwargs)


def _post(path, **kwargs):
    return requests.post(f"{MOCK_URL}{path}", timeout=5, **kwargs)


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

    def test_unknown_op_returns_400(self):
        resp = _post("/services/xauthn/", params={"op": "bogus"}, json={})
        assert resp.status_code == 400
        assert resp.json()["success"] is False


class TestS3Auth:
    def test_authorized(self):
        resp = _get("/services/s3auth/", headers={"Authorization": "LOW foo:foo"})
        assert resp.json()["authorized"] is True

    def test_unauthorized_missing_header(self):
        resp = _get("/services/s3auth/")
        assert resp.status_code == 401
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
        assert borrow_data.get("status") == "ok"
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

    def test_every_variant_is_reachable(self):
        """Two consecutive identical calls would also pass for a memoized
        random pick. What actually matters is that sweeping identifiers
        exposes every variant -- otherwise a CTA state silently becomes
        impossible to preview, which is the whole point of the matrix."""
        seen = set()
        for i in range(400):
            item_id = f"variant_sweep_{i}"
            st = _get("/services/availability/", params={"identifier": item_id}).json()["responses"][item_id]
            seen.add(
                (
                    st["status"],
                    st.get("available_to_browse"),
                    st.get("available_to_borrow"),
                    st.get("available_to_waitlist"),
                )
            )
        assert seen == AVAILABILITY_VARIANTS

    def test_browse_and_borrow_ctas_are_both_reachable(self):
        """user_can_borrow_edition_async() checks available_to_browse before
        available_to_borrow, so a variant setting both only ever renders the
        browse CTA. At least one variant must offer borrow without browse or
        the Borrow CTA is unreachable in dev."""
        offers = set()
        for i in range(400):
            item_id = f"cta_sweep_{i}"
            st = _get("/services/availability/", params={"identifier": item_id}).json()["responses"][item_id]
            if not st.get("is_lendable"):
                continue
            if st.get("available_to_browse"):
                offers.add("browse")
            elif st.get("available_to_borrow"):
                offers.add("borrow")
        assert offers == {"browse", "borrow"}, f"expected both CTAs to be reachable, got {offers or 'neither'}"


class TestGroundtruthAvailability:
    """get_groundtruth_availability_async() posts action=availability to the
    *loans* endpoint and reads `lending_status` -- a different code path from
    /services/availability/, and the one user_can_borrow_edition_async()
    actually depends on."""

    def test_groundtruth_returns_lending_status(self):
        resp = _post("/services/loans/loan/", params={"action": "availability", "identifier": "gtbook"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["lending_status"]["identifier"] == "gtbook"
        assert "is_lendable" in body["lending_status"]

    def test_groundtruth_agrees_with_availability_endpoint(self):
        """The two endpoints must not disagree: a book the CTA logic thinks is
        borrowable but the bulk API calls unavailable would be indistinguishable
        from a real IA inconsistency."""
        for i in range(25):
            item_id = f"agreement_{i}"
            bulk = _get("/services/availability/", params={"identifier": item_id}).json()["responses"][item_id]
            groundtruth = _post(
                "/services/loans/loan/",
                params={"action": "availability", "identifier": item_id},
            ).json()["lending_status"]
            assert bulk == groundtruth, f"{item_id}: bulk={bulk} groundtruth={groundtruth}"


def test_borrow_status():
    resp = _get("/services/borrow/someocaid")
    body = resp.json()
    assert resp.status_code == 200
    assert body["identifier"] == "someocaid"


class TestLoanChangesFeed:
    """GET /services/loans/loan/?action=changes mocks IA's loan changes feed
    needed by scripts/solr_updater/loan_availability_updater.py (see
    get_loan_changes() in openlibrary/core/lending.py)."""

    def test_catchup_seeds_events_in_increasing_uid_order(self):
        resp = _get("/services/loans/loan/", params={"action": "changes", "after_uid": 0, "limit": 2000})
        body = resp.json()
        assert body["status"] == "OK"
        assert body["rows"], "expected at least some seeded rows"
        uids = [row["uid"] for row in body["rows"]]
        assert uids == sorted(uids), "rows must be in monotonically increasing uid order"

    def test_pagination_respects_after_uid(self):
        first = _get("/services/loans/loan/", params={"action": "changes", "after_uid": 0, "limit": 1}).json()
        first_uid = first["rows"][0]["uid"]
        second = _get(
            "/services/loans/loan/",
            params={"action": "changes", "after_uid": first_uid, "limit": 1},
        ).json()
        assert second["rows"][0]["uid"] > first_uid

    def test_row_shape_matches_get_loan_changes_contract(self):
        resp = _get("/services/loans/loan/", params={"action": "changes", "after_uid": 0, "limit": 1})
        row = resp.json()["rows"][0]
        for key in ("time", "identifier", "username", "loan_id", "event_type", "extra", "uid"):
            assert key in row

    def test_unsupported_action_returns_400(self):
        resp = _get("/services/loans/loan/", params={"action": "bogus"})
        assert resp.status_code == 400

    def test_missing_action_returns_422(self):
        resp = _get("/services/loans/loan/")
        assert resp.status_code == 422


def test_a_client_that_stops_reading_does_not_block_others(mock_url):
    address = urlsplit(mock_url)
    with socket.socket() as stalled:
        # A small buffer, so the unread responses fill it and the mock has to wait
        stalled.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        stalled.connect((address.hostname, address.port))
        stalled.sendall(b"GET /services/loans/loan/?action=changes HTTP/1.1\r\nHost: mock\r\n\r\n" * 50)
        time.sleep(0.5)
        assert _post("/services/loans/loan/", json={"method": "loan.query"}).status_code == 200


class TestMatomoMock:
    def test_rejects_unimplemented_methods(self):
        resp = _post("/matomo/index.php", data={"method": "SitesManager.getAllSites", "token_auth": "t"})
        assert resp.json()["result"] == "error"
