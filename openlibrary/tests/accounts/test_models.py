import datetime as dt
import threading
import types
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from unittest import mock
from unittest.mock import AsyncMock, MagicMock

import pytest
import requests
import web
from requests.models import Response

from openlibrary.accounts import InternetArchiveAccount, OpenLibraryAccount, model
from openlibrary.core import lending


def get_username(account):
    return account and account.value


def test_verify_hash():
    secret_key = b"aqXwLJVOcV"
    hash = model.generate_hash(secret_key, b"foo")
    assert model.verify_hash(secret_key, b"foo", hash)


@mock.patch("openlibrary.accounts.model.get_secret_key", return_value="test-secret-key")
def test_parse_s3_cookie_decrypts_a_valid_token(mock_secret_key):
    token = model.encrypt_s3_keys("AKIA123", "secret456")

    assert model.parse_s3_cookie(token) == {"access": "AKIA123", "secret": "secret456"}


def test_parse_s3_cookie_returns_none_when_absent():
    assert model.parse_s3_cookie(None) is None
    assert model.parse_s3_cookie("") is None


@mock.patch("openlibrary.accounts.model.get_secret_key", return_value="test-secret-key")
def test_parse_s3_cookie_returns_none_for_tampered_token(mock_secret_key):
    assert model.parse_s3_cookie("not-a-real-token") is None


def test_xauth_http_error_without_json(monkeypatch):
    xauth = InternetArchiveAccount.xauth
    resp = Response()
    resp.status_code = 500
    resp._content = b"Internal Server Error"
    monkeypatch.setattr(model.requests, "post", lambda url, **kwargs: resp)
    assert xauth("create", s3_key="_", s3_secret="_") == {
        "code": 500,
        "error": "Internal Server Error",
    }


def test_xauth_http_error_with_json(monkeypatch):
    xauth = InternetArchiveAccount.xauth
    resp = Response()
    resp.status_code = 400
    resp._content = b'{"error": "Unknown Parameter Blah"}'
    monkeypatch.setattr(model.requests, "post", lambda url, **kwargs: resp)
    assert xauth("create", s3_key="_", s3_secret="_") == {"error": "Unknown Parameter Blah"}


def test_xauth_passes_timeout_and_handles_request_errors(monkeypatch):
    seen = {}
    resp = Response()
    resp.status_code = 200
    resp._content = b'{"success": true}'

    def fake_post(url, **kwargs):
        seen["timeout"] = kwargs.get("timeout")
        return resp

    monkeypatch.setattr(lending, "config_ia_ol_xauth_s3", {"s3_key": "_", "s3_secret": "_"})
    monkeypatch.setattr(model.requests, "post", fake_post)
    assert InternetArchiveAccount.xauth("info", email="a@example.com") == {"success": True}
    assert seen["timeout"] == 30

    monkeypatch.setattr(model.requests, "post", mock.Mock(side_effect=requests.Timeout("timed out")))
    assert InternetArchiveAccount.xauth("info", email="a@example.com") == {
        "error": "request_timeout",
        "code": 504,
    }
    assert model.audit_accounts("a@example.com", "pw") == {"error": "request_timeout"}
    with pytest.raises(model.OLAuthenticationError, match="request_timeout"):
        InternetArchiveAccount.create("user", "a@example.com", "pw", retries=0)

    monkeypatch.setattr(model.requests, "post", mock.Mock(side_effect=requests.ConnectionError("refused")))
    assert model.audit_accounts("a@example.com", "pw") == {"error": "undefined_error"}
    with pytest.raises(model.OLAuthenticationError, match="undefined_error"):
        InternetArchiveAccount.create("user", "a@example.com", "pw", retries=0)


def test_s3auth_passes_timeout_and_handles_audit_timeout(monkeypatch):
    seen = {}
    resp = Response()
    resp.status_code = 200
    resp._content = b'{"authorized": true, "username": "a@example.com"}'

    def fake_get(url, **kwargs):
        seen["timeout"] = kwargs.get("timeout")
        return resp

    monkeypatch.setattr(lending, "config_ia_s3_auth_url", "https://s3.example.test/")
    monkeypatch.setattr(model.requests, "get", fake_get)
    assert InternetArchiveAccount.s3auth("ak", "sk") == {"authorized": True, "username": "a@example.com"}
    assert seen["timeout"] == 30

    monkeypatch.setattr(model.requests, "get", mock.Mock(side_effect=requests.Timeout("timed out")))
    with pytest.raises(requests.Timeout):
        InternetArchiveAccount.s3auth("ak", "sk")
    assert model.audit_accounts(None, None, s3_access_key="ak", s3_secret_key="sk") == {"error": "request_timeout"}


@pytest.mark.asyncio
async def test_anonymize_test_mode_awaits_all_sql_models(monkeypatch):
    account = OpenLibraryAccount(_key="/people/testuser")
    methods = {
        "booknotes": (model.Booknotes, "delete_all_by_username", 2),
        "ratings": (model.Ratings, "update_username", 3),
        "observations": (model.Observations, "update_username", 4),
        "bookshelves": (model.Bookshelves, "update_username", 5),
        "edits": (model.CommunityEditsQueue, "update_submitter_name", 6),
        "bestbooks": (model.Bestbook, "update_username", 7),
    }
    mocks = {}
    for key, (klass, name, count) in methods.items():
        async_mock = AsyncMock(return_value=count)
        monkeypatch.setattr(klass, name, async_mock)
        mocks[key] = async_mock

    with mock.patch.object(OpenLibraryAccount, "get_activation_link", return_value=model.Link(code="abc123")):
        result = await account.anonymize("203.0.113.7", test=True)

    assert result == {
        "new_username": "anonymous-abc123",
        "booknotes_count": 2,
        "ratings_count": 3,
        "observations_count": 4,
        "bookshelves_count": 5,
        "merge_request_count": 6,
        "bestbooks_count": 7,
    }
    mocks["booknotes"].assert_awaited_once_with("testuser", _test=True)
    for key in ("ratings", "observations", "bookshelves", "edits", "bestbooks"):
        mocks[key].assert_awaited_once_with("testuser", "anonymous-abc123", _test=True)


@pytest.mark.asyncio
async def test_anonymize_sets_ip_only_around_infobase_delete(monkeypatch):
    # Infobase stamps the profile-clearing transaction with the thread-local web.ctx.ip;
    # it must not stay set across the awaits, where other requests share the event loop thread.
    account = OpenLibraryAccount(_key="/people/testuser")
    seen = {}
    web.ctx.ip = None
    monkeypatch.setattr(OpenLibraryAccount, "_delete_infobase_data", lambda self: seen.setdefault("delete", web.ctx.get("ip")))

    async def fake_tables(self, test):
        seen["tables"] = web.ctx.get("ip")
        return {"new_username": "anonymous-abc123"}

    monkeypatch.setattr(OpenLibraryAccount, "_anonymize_tables", fake_tables)

    assert await account.anonymize("203.0.113.7") == {"new_username": "anonymous-abc123"}
    assert seen == {"delete": "203.0.113.7", "tables": None}
    assert web.ctx.get("ip") is None


def test_anonymize_sync_deletes_infobase_data_on_calling_thread(monkeypatch):
    # Infobase saves read the request's thread-local web.ctx.ip, which the async bridge thread lacks.
    account = OpenLibraryAccount(_key="/people/testuser")
    threads = []
    monkeypatch.setattr(OpenLibraryAccount, "_delete_infobase_data", lambda self: threads.append(threading.current_thread()))
    monkeypatch.setattr(OpenLibraryAccount, "_anonymize_tables", AsyncMock(return_value={"new_username": "anonymous-abc123"}))

    assert account.anonymize_sync() == {"new_username": "anonymous-abc123"}
    assert threads == [threading.current_thread()]


@pytest.mark.asyncio
async def test_anonymize_async_runs_infobase_write_in_worker_thread_with_request_ip(monkeypatch):
    account = OpenLibraryAccount(_key="/people/testuser")
    calls = []

    def delete_infobase_data(self):
        calls.append((threading.current_thread(), model.web.ctx.ip))

    monkeypatch.setattr(OpenLibraryAccount, "_delete_infobase_data", delete_infobase_data)
    monkeypatch.setattr(OpenLibraryAccount, "_anonymize_tables", AsyncMock(return_value={"new_username": "anonymous-abc123"}))

    result = await account.anonymize("192.0.2.10")

    assert result == {"new_username": "anonymous-abc123"}
    assert len(calls) == 1
    assert calls[0][0] is not threading.current_thread()
    assert calls[0][1] == "192.0.2.10"


@mock.patch("openlibrary.accounts.model.site")
@mock.patch("openlibrary.accounts.model.web")
def test_get(mock_web, mock_site):
    mock_site.get.return_value = mock_web.ctx.site
    test = True
    email = "test@example.com"
    account = OpenLibraryAccount.get_by_email(email)
    assert account is None

    test_account = OpenLibraryAccount.create(
        username="test",
        email=email,
        password="password",
        displayname="Test User",
        verified=True,
        retries=0,
        test=True,
    )

    mock_site = mock_web.ctx.site
    mock_site.store.get.return_value = {
        "username": "test",
        "itemname": "@test",
        "email": "test@example.com",
        "displayname": "Test User",
        "test": test,
    }

    key = "test/test"
    test_username = test_account.username

    retrieved_account = OpenLibraryAccount.get_by_email(email)
    assert retrieved_account == test_account

    mock_site = mock_web.ctx.site
    mock_site.store.values.return_value = [
        {
            "username": "test",
            "itemname": "@test",
            "email": "test@example.com",
            "displayname": "Test User",
            "test": test,
            "type": "account",
            "name": "internetarchive_itemname",
            "value": test_username,
        }
    ]

    retrieved_account = OpenLibraryAccount.get_by_link(test_username)
    assert retrieved_account
    retrieved_username = get_username(retrieved_account)
    assert retrieved_username == test_username

    mock_site.store.values.return_value[0]["name"] = "username"

    retrieved_account = OpenLibraryAccount.get_by_username(test_username)
    assert retrieved_account
    retrieved_username = get_username(retrieved_account)
    assert retrieved_username == test_username

    key = f"test/{retrieved_username}"
    retrieved_account = OpenLibraryAccount.get_by_key(key)
    assert retrieved_account


def test_send_pd_email_outside_web_py(monkeypatch, request_context_fixture):
    """FastAPI's threadpool threads have no web.ctx.headers or Infogami context."""
    request_context_fixture(lang="en")
    monkeypatch.setattr(model.config, "from_address", "noreply@example.org", raising=False)
    monkeypatch.setattr(OpenLibraryAccount, "pd_authority", "some_org")
    monkeypatch.setattr(OpenLibraryAccount, "displayname", "Zoë O'Neil & Co")
    monkeypatch.setattr(OpenLibraryAccount, "update_pd", update_pd := MagicMock())
    monkeypatch.setattr(model, "get_pd_org", lambda org_id: {"identifier": org_id, "title": "Readers' Aid & Friends"})
    monkeypatch.setattr(web, "sendmail", sendmail := MagicMock())

    account = OpenLibraryAccount(email="patron@example.com")
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(copy_context().run, account.send_pd_email).result()

    sendmail.assert_called_once()
    assert sendmail.call_args.args == ("noreply@example.org", "patron@example.com")
    assert sendmail.call_args.kwargs["subject"] == "Qualifying for Print Disability Special Access"
    message = sendmail.call_args.kwargs["message"]
    assert message.startswith("Hello Zoë O'Neil & Co,\n\nThank you")
    assert "\n\nReaders' Aid & Friends was selected" in message
    assert "https://archive.org/details/some_org?tab=about" in message
    update_pd.assert_called_once_with(rpd=model.PDRequestStatus.EMAILED.value)


# --- InternetArchiveAccount.verify() ---


@mock.patch.object(InternetArchiveAccount, "xauth")
def test_verify_success(mock_xauth):
    # activate response includes token; issue_key is called with it
    mock_xauth.side_effect = [
        {
            "success": True,
            "values": {
                "email": "test@example.com",
                "itemname": "@test",
                "screenname": "test",
                "token": "tok_abc123",
            },
        },
        {"s3": {"access": "AKIAIOSFODNN7EXAMPLE", "secret": "wJalrXUtnFEMI"}, "ttl": 3600},
    ]
    result = InternetArchiveAccount.verify(token="sometoken")
    assert "error" not in result
    assert result["email"] == "test@example.com"
    assert result["s3"]["access"] == "AKIAIOSFODNN7EXAMPLE"
    assert result["s3"]["secret"] == "wJalrXUtnFEMI"
    # Confirm token from activate was forwarded to issue_key as issuer_token
    issue_key_call = mock_xauth.call_args_list[1]
    assert issue_key_call.kwargs.get("issuer_token") == "tok_abc123"


@mock.patch.object(InternetArchiveAccount, "xauth")
def test_verify_issue_key_failure_returns_error(mock_xauth):
    """If issue_key fails after activation, verify() returns an error dict."""
    mock_xauth.side_effect = [
        {
            "success": True,
            "values": {"email": "test@example.com", "itemname": "@test", "screenname": "test"},
        },
        {"success": False, "error": "issue_key_failed"},
    ]
    result = InternetArchiveAccount.verify(token="sometoken")
    assert result.get("error") == "s3_key_issue_failed"


@mock.patch.object(InternetArchiveAccount, "xauth")
def test_verify_invalid_token(mock_xauth):
    mock_xauth.return_value = {"success": False, "values": {"reason": "invalid_token"}}
    result = InternetArchiveAccount.verify(token="badtoken")
    assert result.get("error") == "invalid_token"


@mock.patch.object(InternetArchiveAccount, "xauth")
def test_verify_already_activated(mock_xauth):
    mock_xauth.return_value = {
        "success": False,
        "values": {"reason": "account_already_activated"},
    }
    result = InternetArchiveAccount.verify(token="usedtoken")
    assert result.get("error") == "account_already_activated"


@mock.patch.object(InternetArchiveAccount, "xauth")
def test_verify_xauth_failure_returns_generic_error(mock_xauth):
    mock_xauth.return_value = {"success": False, "error": "server_error"}
    result = InternetArchiveAccount.verify(token="anytoken")
    assert result.get("error") == "server_error"


@mock.patch.object(InternetArchiveAccount, "xauth")
def test_verify_xauth_sends_activate_op(mock_xauth):
    """Confirm the xauthn activate op and token are forwarded correctly."""
    mock_xauth.return_value = {"success": False, "values": {"reason": "invalid_token"}}
    InternetArchiveAccount.verify(token="mytoken")
    assert mock_xauth.called
    call_kwargs = mock_xauth.call_args.kwargs
    assert call_kwargs["op"] == "activate"
    assert call_kwargs["token"] == "mytoken"


@pytest.mark.asyncio
async def test_anonymize_removes_the_ia_link_last(monkeypatch):
    # The Infobase account record holds the IA link, and IA treats "no linked account" as safe to delete.
    # So the tables go first: if they fail, the link is still there and a retry finishes the job.
    account = OpenLibraryAccount(_key="/people/testuser")
    order = []
    monkeypatch.setattr(OpenLibraryAccount, "_delete_infobase_data", lambda self: order.append("infobase"))

    async def fake_tables(self, test):
        order.append("tables")
        return {"new_username": "anonymous-abc123"}

    monkeypatch.setattr(OpenLibraryAccount, "_anonymize_tables", fake_tables)

    await account.anonymize("203.0.113.7")
    assert order == ["tables", "infobase"]


@pytest.mark.asyncio
async def test_anonymize_keeps_the_ia_link_when_the_tables_fail(monkeypatch):
    account = OpenLibraryAccount(_key="/people/testuser")
    deleted = []
    monkeypatch.setattr(OpenLibraryAccount, "_delete_infobase_data", lambda self: deleted.append(True))
    monkeypatch.setattr(OpenLibraryAccount, "_anonymize_tables", AsyncMock(side_effect=RuntimeError("db down")))

    with pytest.raises(RuntimeError):
        await account.anonymize("203.0.113.7")
    with pytest.raises(RuntimeError):
        account.anonymize_sync()
    assert deleted == []


@mock.patch("openlibrary.accounts.model.site")
def test_delete_infobase_data_removes_the_account_record_last(mock_site):
    account = OpenLibraryAccount(_key="/people/testuser", username="testuser", email="Test@Example.com")
    account.get_user = MagicMock(return_value=MagicMock(usergroups=[], key="/people/testuser"))
    store = MagicMock()
    mock_site.get.return_value.store = store

    account._delete_infobase_data()

    deleted = [c.args[0] for c in store.__delitem__.call_args_list]
    # the activation link (the source of the anonymous username), then the account record (the IA link)
    assert deleted[-2:] == ["account/testuser/verify", "account/testuser"]
    assert "account-email/test@example.com" in deleted


class TestLastLoginUpdate:
    def _make_account(self, last_login=None):
        data = {"_key": "account/testuser", "username": "testuser"}
        if last_login is not None:
            data["last_login"] = last_login
        return model.Account(web.storage(data))

    def _fake_dt(self, now):
        class FakeDatetime(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return now

        return types.SimpleNamespace(datetime=FakeDatetime, timedelta=dt.timedelta, UTC=dt.UTC)

    def test_update_last_login_skips_when_fresh(self, monkeypatch):
        now = dt.datetime(2026, 1, 1, 12, 0, 0)
        account = self._make_account(last_login="2026-01-01T11:30:00")
        store = mock.MagicMock()
        mock_site = mock.Mock()
        mock_site.store = store
        monkeypatch.setattr(model, "dt", self._fake_dt(now))

        with mock.patch("openlibrary.accounts.model.site") as site_mock:
            site_mock.get.return_value = mock_site
            account._update_last_login_best_effort()

        store.get.assert_not_called()
        store.__setitem__.assert_not_called()

    def test_update_last_login_skips_when_exactly_one_hour_old(self, monkeypatch):
        now = dt.datetime(2026, 1, 1, 12, 0, 0)
        account = self._make_account(last_login="2026-01-01T11:00:00")
        store = mock.MagicMock()
        mock_site = mock.Mock()
        mock_site.store = store
        monkeypatch.setattr(model, "dt", self._fake_dt(now))

        with mock.patch("openlibrary.accounts.model.site") as site_mock:
            site_mock.get.return_value = mock_site
            account._update_last_login_best_effort()

        store.get.assert_not_called()
        store.__setitem__.assert_not_called()

    def test_update_last_login_writes_when_stale(self, monkeypatch):
        now = dt.datetime(2026, 1, 1, 12, 0, 0)
        account = self._make_account(last_login="2026-01-01T10:30:00")
        store = mock.MagicMock()
        store.get.return_value = {"_key": "account/testuser", "username": "testuser", "last_login": "2026-01-01T10:30:00", "status": "active"}
        mock_site = mock.Mock()
        mock_site.store = store
        monkeypatch.setattr(model, "dt", self._fake_dt(now))

        with mock.patch("openlibrary.accounts.model.site") as site_mock:
            site_mock.get.return_value = mock_site
            account._update_last_login_best_effort()

        store.get.assert_called_once_with("account/testuser")
        assert store.__setitem__.call_args.args == (
            "account/testuser",
            {"_key": "account/testuser", "username": "testuser", "last_login": "2026-01-01T12:00:00", "status": "active"},
        )
        assert account["last_login"] == "2026-01-01T12:00:00"

    def test_update_last_login_writes_when_missing(self, monkeypatch):
        now = dt.datetime(2026, 1, 1, 12, 0, 0)
        account = self._make_account(last_login=None)
        store = mock.MagicMock()
        store.get.return_value = {"_key": "account/testuser", "username": "testuser"}
        mock_site = mock.Mock()
        mock_site.store = store
        monkeypatch.setattr(model, "dt", self._fake_dt(now))

        with mock.patch("openlibrary.accounts.model.site") as site_mock:
            site_mock.get.return_value = mock_site
            account._update_last_login_best_effort()

        store.__setitem__.assert_called_once_with("account/testuser", {"_key": "account/testuser", "username": "testuser", "last_login": "2026-01-01T12:00:00"})

    def test_update_last_login_treats_malformed_timestamp_as_stale(self, monkeypatch):
        now = dt.datetime(2026, 1, 1, 12, 0, 0)
        account = self._make_account(last_login="not-a-date")
        store = mock.MagicMock()
        store.get.return_value = {"_key": "account/testuser", "username": "testuser", "last_login": "not-a-date"}
        mock_site = mock.Mock()
        mock_site.store = store
        monkeypatch.setattr(model, "dt", self._fake_dt(now))

        with mock.patch("openlibrary.accounts.model.site") as site_mock:
            site_mock.get.return_value = mock_site
            account._update_last_login_best_effort()

        store.__setitem__.assert_called_once()

    def test_update_last_login_writes_when_timestamp_is_in_future(self, monkeypatch):
        now = dt.datetime(2026, 1, 1, 12, 0, 0)
        account = self._make_account(last_login="2026-01-01T12:30:00")
        store = mock.MagicMock()
        store.get.return_value = {"_key": "account/testuser", "username": "testuser", "last_login": "2026-01-01T12:30:00"}
        mock_site = mock.Mock()
        mock_site.store = store
        monkeypatch.setattr(model, "dt", self._fake_dt(now))

        with mock.patch("openlibrary.accounts.model.site") as site_mock:
            site_mock.get.return_value = mock_site
            account._update_last_login_best_effort()

        store.__setitem__.assert_called_once_with("account/testuser", {"_key": "account/testuser", "username": "testuser", "last_login": "2026-01-01T12:00:00"})

    def test_update_last_login_skips_when_timezone_aware_timestamp_is_fresh(self, monkeypatch):
        now = dt.datetime(2026, 1, 1, 12, 0, 0)
        fake_dt = self._fake_dt(now)
        account = self._make_account(last_login=fake_dt.datetime(2026, 1, 1, 11, 30, 0, tzinfo=dt.UTC))
        store = mock.MagicMock()
        mock_site = mock.Mock()
        mock_site.store = store
        monkeypatch.setattr(model, "dt", fake_dt)

        with mock.patch("openlibrary.accounts.model.site") as site_mock:
            site_mock.get.return_value = mock_site
            account._update_last_login_best_effort()

        store.get.assert_not_called()
        store.__setitem__.assert_not_called()

    def test_update_last_login_treats_invalid_non_string_timestamp_as_stale(self, monkeypatch):
        now = dt.datetime(2026, 1, 1, 12, 0, 0)
        account = self._make_account(last_login={"bad": "value"})
        store = mock.MagicMock()
        store.get.return_value = {"_key": "account/testuser", "username": "testuser", "last_login": {"bad": "value"}}
        mock_site = mock.Mock()
        mock_site.store = store
        monkeypatch.setattr(model, "dt", self._fake_dt(now))

        with mock.patch("openlibrary.accounts.model.site") as site_mock:
            site_mock.get.return_value = mock_site
            account._update_last_login_best_effort()

        store.__setitem__.assert_called_once()

    def test_update_last_login_lock_conflict_is_best_effort(self, monkeypatch):
        now = dt.datetime(2026, 1, 1, 12, 0, 0)
        account = self._make_account(last_login="2026-01-01T10:00:00")

        class LockNotAvailable(Exception):
            sqlstate = "55P03"

        store = mock.MagicMock()
        store.get.return_value = {"_key": "account/testuser", "username": "testuser", "last_login": "2026-01-01T10:00:00"}
        store.__setitem__.side_effect = LockNotAvailable()
        mock_site = mock.Mock()
        mock_site.store = store
        monkeypatch.setattr(model, "dt", self._fake_dt(now))

        with mock.patch("openlibrary.accounts.model.site") as site_mock:
            site_mock.get.return_value = mock_site
            account._update_last_login_best_effort()

        assert account["last_login"] == "2026-01-01T10:00:00"

    def test_update_last_login_generic_failure_is_best_effort(self, monkeypatch):
        now = dt.datetime(2026, 1, 1, 12, 0, 0)
        account = self._make_account(last_login="2026-01-01T10:00:00")
        store = mock.MagicMock()
        store.get.return_value = {"_key": "account/testuser", "username": "testuser"}
        store.__setitem__.side_effect = RuntimeError("boom")
        mock_site = mock.Mock()
        mock_site.store = store
        monkeypatch.setattr(model, "dt", self._fake_dt(now))

        with mock.patch("openlibrary.accounts.model.site") as site_mock:
            site_mock.get.return_value = mock_site
            account._update_last_login_best_effort()

        assert account["last_login"] == "2026-01-01T10:00:00"

    def test_is_last_login_lock_conflict_detects_name_without_sqlstate(self):
        class LockNotAvailable(Exception):
            pass

        assert model.Account._is_last_login_lock_conflict(LockNotAvailable()) is True

    def test_is_last_login_lock_conflict_detects_wrapped_sqlstate(self):
        class Wrapped(Exception):
            pass

        exc = Wrapped()
        exc.orig = type("Orig", (Exception,), {"sqlstate": "55P03"})()

        assert model.Account._is_last_login_lock_conflict(exc) is True


class TestLoginLastLogin:
    def _fake_dt(self, now):
        class FakeDatetime(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return now

        return types.SimpleNamespace(datetime=FakeDatetime, timedelta=dt.timedelta, UTC=dt.UTC)

    def test_account_login_updates_last_login_without_full_save(self, monkeypatch):
        now = dt.datetime(2026, 1, 1, 12, 0, 0)
        account = model.Account(web.storage({"_key": "account/testuser", "username": "testuser", "status": "active"}))
        store = mock.MagicMock()
        store.get.return_value = {"_key": "account/testuser", "username": "testuser", "status": "active", "email": "x@example.com"}
        mock_site = mock.Mock()
        mock_site.store = store
        mock_site.login.return_value = None
        monkeypatch.setattr(model, "dt", self._fake_dt(now))
        save = mock.Mock()
        monkeypatch.setattr(account, "_save", save)

        with mock.patch("openlibrary.accounts.model.site") as site_mock:
            site_mock.get.return_value = mock_site
            result = account.login("password")

        assert result == "ok"
        save.assert_not_called()
        assert store.__setitem__.call_args.args[1]["email"] == "x@example.com"
        assert store.__setitem__.call_args.args[1]["last_login"] == "2026-01-01T12:00:00"

    def test_account_login_succeeds_when_last_login_write_lock_conflicts(self, monkeypatch):
        now = dt.datetime(2026, 1, 1, 12, 0, 0)
        account = model.Account(web.storage({"_key": "account/testuser", "username": "testuser", "status": "active"}))

        class LockNotAvailable(Exception):
            pass

        store = mock.MagicMock()
        store.get.return_value = {"_key": "account/testuser", "username": "testuser"}
        store.__setitem__.side_effect = LockNotAvailable()
        mock_site = mock.Mock()
        mock_site.store = store
        mock_site.login.return_value = None
        monkeypatch.setattr(model, "dt", self._fake_dt(now))

        with mock.patch("openlibrary.accounts.model.site") as site_mock:
            site_mock.get.return_value = mock_site
            result = account.login("password")

        assert result == "ok"

    def test_account_login_does_not_swallow_auth_errors(self, monkeypatch):
        account = model.Account(web.storage({"_key": "account/testuser", "username": "testuser", "status": "active"}))
        mock_site = mock.Mock()
        mock_site.login.side_effect = model.ClientException("bad", "msg", '{"code": "account_bad_password"}')
        update = mock.Mock()
        monkeypatch.setattr(model.Account, "_update_last_login_best_effort", update)

        with mock.patch("openlibrary.accounts.model.site") as site_mock:
            site_mock.get.return_value = mock_site
            result = account.login("password")

        assert result == "account_bad_password"
        update.assert_not_called()


def test_openlibrary_account_update_last_login_delegates(monkeypatch):
    account = OpenLibraryAccount(_key="account/testuser")
    helper = mock.Mock()
    monkeypatch.setattr(model.Account, "_update_last_login_best_effort", helper)

    account.update_last_login()

    helper.assert_called_once_with()
