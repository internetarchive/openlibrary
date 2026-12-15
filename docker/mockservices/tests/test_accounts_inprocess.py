"""Signup, verification and login against the mock IA account service."""

import importlib.util
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

MOCKSERVICES_MAIN = Path(__file__).parents[1] / "main.py"
EMAIL = "reader@example.com"
PASSWORD = "correct horse"


def _load_mock():
    spec = importlib.util.spec_from_file_location("ol_mockservices_accounts_main", MOCKSERVICES_MAIN)
    if spec is None or spec.loader is None:
        pytest.fail(f"could not load {MOCKSERVICES_MAIN}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Mock:
    def __init__(self, monkeypatch):
        self.module = _load_mock()
        self.client = TestClient(self.module.app)
        self.outbox = []
        monkeypatch.setattr(self.module, "_send_mail", lambda to, subject, body: self.outbox.append((to, subject, body)))

    def xauth(self, op, **body):
        return self.client.post("/services/xauthn/", params={"op": op}, json=body).json()

    def sign_up(self, email=EMAIL, screenname="reader"):
        return self.xauth("create", email=email, screenname=screenname, password=PASSWORD)

    def verify(self, **extra):
        token = re.search(r"/account/verify\?t=(\S+)", self.outbox[-1][2])[1]
        return self.xauth("activate", token=token, **extra)

    def s3auth(self, keys):
        return self.client.get("/services/s3auth/", headers={"Authorization": f"LOW {keys['access']}:{keys['secret']}"}).json()

    def loans(self, **data):
        return self.client.post("/services/loans/loan/", data=data).json()


@pytest.fixture
def mock(monkeypatch, tmp_path):
    monkeypatch.setenv("MOCK_ACCOUNTS_FILE", str(tmp_path / "accounts.json"))
    return Mock(monkeypatch)


def test_unregistered_email_has_no_account(mock):
    # InternetArchiveAccount.get() treats empty "values" as no account.
    assert mock.xauth("info", email=EMAIL)["values"] == {}


def test_signup_emails_a_link_that_verifies_the_account(mock):
    assert mock.sign_up()["success"] is True
    assert [(to, subject) for to, subject, _ in mock.outbox] == [(EMAIL, "Verify your Internet Archive account")]
    assert mock.xauth("info", email=EMAIL)["values"]["verified"] is False
    assert mock.xauth("authenticate", email=EMAIL, password=PASSWORD)["values"] == {"reason": "account_not_verified"}

    values = mock.verify(**{"welcome-email": True})["values"]
    assert (values["email"], values["itemname"], values["verified"]) == (EMAIL, "@reader", True)
    assert mock.outbox[-1][1] == "Welcome to the Internet Archive"


def test_verification_link_works_once(mock):
    mock.sign_up()
    assert mock.verify()["success"] is True
    assert mock.verify()["success"] is False


@pytest.mark.parametrize("token", [None, "", "made-up"])
def test_bad_verification_token_is_refused(mock, token):
    mock.sign_up()
    mock.verify()
    assert mock.xauth("activate", token=token)["success"] is False


def test_verified_account_logs_in_as_itself(mock):
    mock.sign_up()
    mock.verify()
    assert mock.xauth("authenticate", email=EMAIL, password="wrong")["values"] == {"reason": "bad_password"}
    values = mock.xauth("authenticate", email=EMAIL.upper(), password=PASSWORD)["values"]
    assert values["itemname"] == "@reader"
    assert mock.xauth("issue_key", email=EMAIL)["s3"] == {"access": values["access"], "secret": values["secret"]}

    owner = mock.s3auth(values)
    assert (owner["username"], owner["itemname"]) == (EMAIL, "@reader")


def test_login_code_is_emailed_and_logs_in_as_the_account(mock):
    mock.sign_up()
    mock.verify()
    mock.xauth("issue_otp", email=EMAIL)
    to, _, body = mock.outbox[-1]
    assert to == EMAIL
    code = re.search(r"\d{6}", body)[0]
    assert mock.xauth("redeem_otp", email=EMAIL, password=code)["values"]["itemname"] == "@reader"


def test_taken_email_and_screenname_are_refused(mock):
    mock.sign_up()
    assert "email" in mock.sign_up(screenname="other")["values"]
    # InternetArchiveAccount.create() retries with a suffix when "screenname" is the failure.
    assert "screenname" in mock.sign_up(email="other@example.com", screenname="Reader")["values"]
    assert "screenname" in mock.sign_up(email="other@example.com", screenname="openlibrary")["values"]


def test_unknown_email_logs_in_as_admin_without_reserving_the_email(mock, monkeypatch):
    values = mock.xauth("authenticate", email=EMAIL, password="anything")["values"]
    assert values["itemname"] == "@openlibrary"
    assert mock.xauth("info", email=EMAIL)["values"]["itemname"] == "@openlibrary"

    monkeypatch.setattr(mock.module, "_ADMIN_ALIAS_SECONDS", 0)
    assert mock.xauth("info", email=EMAIL)["values"] == {}
    assert mock.sign_up()["success"] is True


def test_unknown_keys_belong_to_the_admin(mock):
    assert mock.s3auth({"access": "foo", "secret": "foo"})["itemname"] == "@openlibrary"


def test_loans_belong_to_the_owner_of_the_s3_keys(mock):
    mock.sign_up()
    mock.verify()
    keys = mock.xauth("issue_key", email=EMAIL)["s3"]
    mock.loans(action="borrow_book", identifier="somebook", **keys)
    assert [loan["identifier"] for loan in mock.loans(method="loan.query", userid="@reader")["result"]] == ["somebook"]
    assert mock.loans(method="loan.query", userid="@openlibrary")["result"] == []


def test_accounts_survive_a_restart(mock, monkeypatch):
    mock.sign_up()
    mock.verify()
    assert Mock(monkeypatch).xauth("authenticate", email=EMAIL, password=PASSWORD)["values"]["itemname"] == "@reader"


def test_signup_succeeds_when_mailpit_is_down(mock, monkeypatch):
    def refuse(*args):
        raise ConnectionRefusedError

    monkeypatch.setattr(mock.module, "_send_mail", refuse)
    assert mock.sign_up()["success"] is True
