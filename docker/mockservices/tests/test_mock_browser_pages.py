"""The parts of the mock that a browser loads."""

from uuid import uuid4

import pytest
import requests

LOANS = "/services/loans/loan/"


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize(
    ("response", "status", "answer"),
    [
        ("mock-pass", 200, {"success": True}),
        ("mock-reject", 200, {"success": False, "error-codes": ["invalid-input-response"]}),
        ("", 200, {"success": False, "error-codes": ["missing-input-response"]}),
        ("mock-outage", 503, {}),
    ],
)
def test_siteverify_gives_the_outcome_chosen_in_the_widget(mock_url, method, response, status, answer):
    params = {"secret": "fake", "response": response}
    resp = requests.request(method, f"{mock_url}/recaptcha/api/siteverify", params=params, timeout=5)
    assert resp.status_code == status
    assert resp.json() == answer


def test_recaptcha_script(mock_url):
    resp = requests.get(f"{mock_url}/recaptcha/api.js", timeout=5)
    assert resp.headers["Content-Type"].startswith("text/javascript")
    assert "window.grecaptcha" in resp.text


def test_reader_opens_only_for_the_patron_with_the_loan(mock_url):
    book = f"reader-{uuid4().hex}"

    def read(user):
        return requests.get(f"{mock_url}/bookreader/BookReaderAuth.php", params={"id": book, "iaUserId": user}, timeout=5)

    requests.post(mock_url + LOANS, params={"action": "browse_book", "identifier": book}, data={"userid": "@reader"}, timeout=5)
    assert read("@reader").status_code == 200
    assert f"You're reading {book}" in read("@reader").text
    assert read("@other").status_code == 403

    requests.post(mock_url + LOANS, params={"action": "return_loan", "identifier": book}, data={"userid": "@reader"}, timeout=5)
    assert read("@reader").status_code == 403


def test_reader_escapes_its_parameters(mock_url):
    resp = requests.get(f"{mock_url}/bookreader/BookReaderAuth.php", params={"id": "<script>alert(1)</script>"}, timeout=5)
    assert "<script>" not in resp.text
