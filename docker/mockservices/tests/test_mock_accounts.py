"""Signup, verification and login against the mock IA account service."""

import re
from uuid import uuid4

import pytest
import requests

PASSWORD = "correct horse"


class Patron:
    """Someone with an email and screenname nobody else has, using the mock at `url`."""

    def __init__(self, url, inbox=None):
        self.url = url
        self.inbox = inbox
        self.name = f"reader{uuid4().hex[:10]}"
        self.email = f"{self.name}@example.com"

    def xauth(self, op, **body):
        return requests.post(f"{self.url}/services/xauthn/", params={"op": op}, json=body, timeout=5).json()

    def sign_up(self, **changes):
        return self.xauth("create", **{"email": self.email, "screenname": self.name, "password": PASSWORD} | changes)

    def verify(self, **extra):
        _, text = self.inbox(self.email)[0]
        self.token = re.search(r"/account/verify\?t=(\S+)", text)[1]
        return self.xauth("activate", token=self.token, **extra)

    def log_in(self, **changes):
        return self.xauth("authenticate", **{"email": self.email, "password": PASSWORD} | changes)

    def s3auth(self, keys):
        headers = {"Authorization": f"LOW {keys['access']}:{keys['secret']}"}
        return requests.get(f"{self.url}/services/s3auth/", headers=headers, timeout=5).json()

    def loans(self, **data):
        return requests.post(f"{self.url}/services/loans/loan/", data=data, timeout=5).json()


@pytest.fixture
def patron(mock_url, inbox):
    return Patron(mock_url, inbox)


def test_unregistered_email_has_no_account(patron):
    # InternetArchiveAccount.get() treats empty "values" as no account.
    assert patron.xauth("info", email=patron.email)["values"] == {}


def test_signup_emails_a_link_that_verifies_the_account(patron):
    assert patron.sign_up()["success"] is True
    assert [subject for subject, _ in patron.inbox(patron.email)] == ["Verify your Internet Archive account"]
    assert patron.xauth("info", email=patron.email)["values"]["verified"] is False
    assert patron.log_in()["values"] == {"reason": "account_not_verified"}

    values = patron.verify(**{"welcome-email": True})["values"]
    assert (values["email"], values["itemname"], values["verified"]) == (patron.email, f"@{patron.name}", True)
    assert patron.inbox(patron.email)[-1][0] == "Welcome to the Internet Archive"


def test_verification_link_works_once(patron):
    patron.sign_up()
    assert patron.verify()["success"] is True
    assert patron.xauth("activate", token=patron.token)["success"] is False


@pytest.mark.parametrize("token", [None, "", "made-up"])
def test_bad_verification_token_is_refused(patron, token):
    patron.sign_up()
    patron.verify()
    assert patron.xauth("activate", token=token)["success"] is False


def test_verified_account_logs_in_as_itself(patron):
    patron.sign_up()
    patron.verify()
    assert patron.log_in(password="wrong")["values"] == {"reason": "bad_password"}
    values = patron.log_in(email=patron.email.upper())["values"]
    assert values["itemname"] == f"@{patron.name}"
    assert patron.xauth("info", itemname=values["itemname"])["values"]["email"] == patron.email
    assert not {"access", "secret"} & set(values)

    keys = patron.xauth("issue_key", email=patron.email)["s3"]
    assert patron.xauth("issue_key", itemname=values["itemname"])["s3"] == keys
    owner = patron.s3auth(keys)
    assert (owner["username"], owner["itemname"]) == (patron.email, f"@{patron.name}")


def test_login_code_is_emailed_and_logs_in_as_the_account(patron):
    patron.sign_up()
    assert patron.xauth("redeem_otp", email=patron.email, password="123456")["values"] == {"reason": "account_not_verified"}
    patron.verify()
    patron.xauth("issue_otp", email=patron.email)
    code = re.search(r"\d{6}", patron.inbox(patron.email)[-1][1])[0]
    assert patron.xauth("redeem_otp", email=patron.email, password=code)["values"]["itemname"] == f"@{patron.name}"


def test_taken_email_and_screenname_are_refused(patron):
    patron.sign_up()
    assert "email" in patron.sign_up(screenname="other")["values"]
    # InternetArchiveAccount.create() retries with a suffix when "screenname" is the failure.
    assert "screenname" in patron.sign_up(email=f"x{patron.email}", screenname=patron.name.upper())["values"]
    assert "screenname" in patron.sign_up(email=f"x{patron.email}", screenname="openlibrary")["values"]


def test_unknown_email_logs_in_as_admin_without_reserving_the_email(patron):
    assert patron.log_in(password="anything")["values"]["itemname"] == "@openlibrary"
    assert patron.xauth("info", email=patron.email)["values"]["itemname"] == "@openlibrary"
    assert patron.sign_up()["success"] is True


def test_admin_keys(patron):
    assert patron.s3auth({"access": "foo", "secret": "foo"})["itemname"] == "@openlibrary"


def test_loans_belong_to_the_owner_of_the_s3_keys(patron):
    patron.sign_up()
    keys = patron.xauth("issue_key", email=patron.email)["s3"]
    patron.loans(action="borrow_book", identifier=patron.name, **keys)
    assert [loan["identifier"] for loan in patron.loans(method="loan.query", userid=f"@{patron.name}")["result"]] == [patron.name]
    assert patron.loans(method="loan.query", userid="@openlibrary", identifier=patron.name)["result"] == []


def test_an_address_cannot_add_email_headers(patron):
    address = f"{patron.email}\r\nBcc: other@example.com"
    patron.sign_up(email=address)
    assert patron.inbox(patron.email) == []


def test_accounts_survive_a_restart_and_signup_works_without_a_mail_server(run_mock, tmp_path):
    options = {"MOCK_ACCOUNTS_FILE": str(tmp_path / "accounts.json")}
    no_mail_server = ("-smtp", "127.0.0.1:1")
    with run_mock(*no_mail_server, **options) as url:
        patron = Patron(url)
        assert patron.sign_up()["success"] is True
    with run_mock(*no_mail_server, **options) as url:
        patron.url = url
        assert patron.xauth("info", email=patron.email)["values"]["itemname"] == f"@{patron.name}"
