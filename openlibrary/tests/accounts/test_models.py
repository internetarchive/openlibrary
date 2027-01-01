import threading
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from unittest import mock
from unittest.mock import AsyncMock, MagicMock

import httpx2
import pytest
import web
from prometheus_client import REGISTRY

from openlibrary.accounts import InternetArchiveAccount, OpenLibraryAccount, model
from openlibrary.core import lending
from openlibrary.utils import server_timing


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


XAUTH_URL = "https://archive.example.test/services/xauthn/"
S3AUTH_URL = "https://archive.example.test/services/s3auth/"


def make_response(status_code=200, content=b"", url=XAUTH_URL):
    return httpx2.Response(status_code, content=content, request=httpx2.Request("POST", url))


def call_count(call: str, outcome: str) -> float:
    return REGISTRY.get_sample_value("ol_backend_call_seconds_count", {"server": server_timing._server, "call": call, "outcome": outcome}) or 0


def test_xauth_http_error_without_json(monkeypatch):
    resp = make_response(500, b"Internal Server Error")
    monkeypatch.setattr(model.httpx2, "post", lambda url, **kwargs: resp)
    assert InternetArchiveAccount.xauth("create", s3_key="_", s3_secret="_") == {
        "code": 500,
        "error": "Internal Server Error",
    }


def test_xauth_http_error_with_json(monkeypatch):
    resp = make_response(400, b'{"error": "Unknown Parameter Blah"}')
    monkeypatch.setattr(model.httpx2, "post", lambda url, **kwargs: resp)
    assert InternetArchiveAccount.xauth("create", s3_key="_", s3_secret="_") == {"error": "Unknown Parameter Blah"}


def test_xauth_passes_params_headers_and_redirects(monkeypatch):
    resp = make_response(200, b'{"success": true}')
    post = mock.Mock(return_value=resp)
    monkeypatch.setattr(model.httpx2, "post", post)
    monkeypatch.setattr(lending, "config_ia_xauth_api_url", XAUTH_URL)
    monkeypatch.setattr(lending, "config_ia_ol_xauth_s3", {"s3_key": "_", "s3_secret": "_"})

    assert InternetArchiveAccount.xauth("info", test=1, headers={"X-Test": "1"}, email="a@example.com") == {"success": True}
    assert post.call_args.args == (XAUTH_URL,)
    assert post.call_args.kwargs == {
        "params": {"op": "info", "developer": 1},
        "json": {"email": "a@example.com", "access": "_", "secret": "_"},
        "headers": {"X-Test": "1"},
        "timeout": 30,
        "follow_redirects": True,
    }


def test_xauth_403_raises_security_error(monkeypatch):
    monkeypatch.setattr(lending, "config_ia_ol_xauth_s3", {"s3_key": "_", "s3_secret": "_"})
    monkeypatch.setattr(model.httpx2, "post", mock.Mock(return_value=make_response(403, b"forbidden")))
    with pytest.raises(model.OLAuthenticationError, match="security_error"):
        InternetArchiveAccount.xauth("info")


def test_xauth_passes_timeout_and_handles_request_errors(monkeypatch):
    seen = {}
    resp = make_response(200, b'{"success": true}')

    def fake_post(url, **kwargs):
        seen["timeout"] = kwargs.get("timeout")
        return resp

    monkeypatch.setattr(lending, "config_ia_ol_xauth_s3", {"s3_key": "_", "s3_secret": "_"})
    monkeypatch.setattr(model.httpx2, "post", fake_post)
    assert InternetArchiveAccount.xauth("info", email="a@example.com") == {"success": True}
    assert seen["timeout"] == 30

    monkeypatch.setattr(model.httpx2, "post", mock.Mock(side_effect=httpx2.ReadTimeout("timed out")))
    assert InternetArchiveAccount.xauth("info", email="a@example.com") == {
        "error": "request_timeout",
        "code": 504,
    }
    assert model.audit_accounts("a@example.com", "pw") == {"error": "request_timeout"}
    with pytest.raises(model.OLAuthenticationError, match="request_timeout"):
        InternetArchiveAccount.create("user", "a@example.com", "pw", retries=0)

    monkeypatch.setattr(model.httpx2, "post", mock.Mock(side_effect=httpx2.ConnectError("refused")))
    assert InternetArchiveAccount.xauth("info", email="a@example.com") == {"error": "refused", "code": 502}
    assert model.audit_accounts("a@example.com", "pw") == {"error": "undefined_error"}
    with pytest.raises(model.OLAuthenticationError, match="undefined_error"):
        InternetArchiveAccount.create("user", "a@example.com", "pw", retries=0)

    monkeypatch.setattr(model.httpx2, "post", mock.Mock(return_value=make_response(504, b"gateway timeout")))
    with pytest.raises(model.OLAuthenticationError, match="request_timeout"):
        InternetArchiveAccount.create("user", "a@example.com", "pw", retries=0)
    assert InternetArchiveAccount.xauth("info", email="a@example.com") == {
        "error": "gateway timeout",
        "code": 504,
    }


def test_xauth_and_s3auth_timing_outcomes(monkeypatch):
    outcomes = ("ok", "error", "timeout")
    xauth_before = {outcome: call_count("ia-xauthn", outcome) for outcome in outcomes}
    s3auth_before = {outcome: call_count("ia-s3auth", outcome) for outcome in outcomes}

    monkeypatch.setattr(lending, "config_ia_ol_xauth_s3", {"s3_key": "_", "s3_secret": "_"})
    monkeypatch.setattr(model.httpx2, "post", mock.Mock(return_value=make_response(503, b"down")))
    assert InternetArchiveAccount.xauth("info")["code"] == 503
    monkeypatch.setattr(model.httpx2, "post", mock.Mock(side_effect=httpx2.ReadTimeout("timed out")))
    assert InternetArchiveAccount.xauth("info")["code"] == 504

    monkeypatch.setattr(lending, "config_ia_s3_auth_url", S3AUTH_URL)
    monkeypatch.setattr(model.httpx2, "get", mock.Mock(return_value=make_response(503, b"down", S3AUTH_URL)))
    assert InternetArchiveAccount.s3auth("ak", "sk")["code"] == 503
    monkeypatch.setattr(model.httpx2, "get", mock.Mock(side_effect=httpx2.ReadTimeout("timed out")))
    with pytest.raises(httpx2.ReadTimeout):
        InternetArchiveAccount.s3auth("ak", "sk")

    assert {outcome: call_count("ia-xauthn", outcome) - xauth_before[outcome] for outcome in outcomes} == {
        "ok": 0,
        "error": 1,
        "timeout": 1,
    }
    assert {outcome: call_count("ia-s3auth", outcome) - s3auth_before[outcome] for outcome in outcomes} == {
        "ok": 0,
        "error": 1,
        "timeout": 1,
    }


def test_s3auth_passes_headers_and_redirects(monkeypatch):
    resp = make_response(200, b'{"authorized": true, "username": "a@example.com"}', S3AUTH_URL)
    get = mock.Mock(return_value=resp)
    monkeypatch.setattr(lending, "config_ia_s3_auth_url", S3AUTH_URL)
    monkeypatch.setattr(model.httpx2, "get", get)

    assert InternetArchiveAccount.s3auth("ak", "sk") == {"authorized": True, "username": "a@example.com"}
    assert get.call_args.args == (S3AUTH_URL,)
    assert get.call_args.kwargs == {
        "headers": {"Content-Type": "application/json", "authorization": "LOW ak:sk"},
        "timeout": 30,
        "follow_redirects": True,
    }


def test_s3auth_http_error_and_invalid_json(monkeypatch):
    monkeypatch.setattr(lending, "config_ia_s3_auth_url", S3AUTH_URL)
    monkeypatch.setattr(model.httpx2, "get", mock.Mock(return_value=make_response(401, b"unauthorized", S3AUTH_URL)))
    assert InternetArchiveAccount.s3auth("ak", "sk") == {"error": "unauthorized", "code": 401}

    monkeypatch.setattr(model.httpx2, "get", mock.Mock(return_value=make_response(200, b"not json", S3AUTH_URL)))
    result = InternetArchiveAccount.s3auth("ak", "sk")
    assert result["code"] == 200
    assert "Expecting value" in result["error"]


def test_s3auth_passes_timeout_and_handles_audit_timeout(monkeypatch):
    seen = {}
    resp = make_response(200, b'{"authorized": true, "username": "a@example.com"}', S3AUTH_URL)

    def fake_get(url, **kwargs):
        seen["timeout"] = kwargs.get("timeout")
        return resp

    monkeypatch.setattr(lending, "config_ia_s3_auth_url", S3AUTH_URL)
    monkeypatch.setattr(model.httpx2, "get", fake_get)
    assert InternetArchiveAccount.s3auth("ak", "sk") == {"authorized": True, "username": "a@example.com"}
    assert seen["timeout"] == 30

    monkeypatch.setattr(model.httpx2, "get", mock.Mock(side_effect=httpx2.ReadTimeout("timed out")))
    with pytest.raises(httpx2.ReadTimeout):
        InternetArchiveAccount.s3auth("ak", "sk")
    assert model.audit_accounts(None, None, s3_access_key="ak", s3_secret_key="sk") == {"error": "request_timeout"}

    monkeypatch.setattr(model.httpx2, "get", mock.Mock(side_effect=httpx2.ConnectError("refused")))
    with pytest.raises(httpx2.ConnectError):
        InternetArchiveAccount.s3auth("ak", "sk")
    assert model.audit_accounts(None, None, s3_access_key="ak", s3_secret_key="sk") == {"error": "undefined_error"}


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
        result = await account.anonymize(test=True)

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


def test_anonymize_sync_deletes_infobase_data_on_calling_thread(monkeypatch):
    # The cleanup is synchronous, so it must not block the async bridge's event loop.
    account = OpenLibraryAccount(_key="/people/testuser")
    threads = []
    monkeypatch.setattr(OpenLibraryAccount, "_delete_infobase_data", lambda self: threads.append(threading.current_thread()))
    monkeypatch.setattr(OpenLibraryAccount, "_anonymize_tables", AsyncMock(return_value={"new_username": "anonymous-abc123"}))

    assert account.anonymize_sync() == {"new_username": "anonymous-abc123"}
    assert threads == [threading.current_thread()]


@pytest.mark.asyncio
async def test_anonymize_async_runs_infobase_write_in_worker_thread(monkeypatch):
    account = OpenLibraryAccount(_key="/people/testuser")
    calls = []

    def delete_infobase_data(self):
        calls.append(threading.current_thread())

    monkeypatch.setattr(OpenLibraryAccount, "_delete_infobase_data", delete_infobase_data)
    monkeypatch.setattr(OpenLibraryAccount, "_anonymize_tables", AsyncMock(return_value={"new_username": "anonymous-abc123"}))

    result = await account.anonymize()

    assert result == {"new_username": "anonymous-abc123"}
    assert len(calls) == 1
    assert calls[0] is not threading.current_thread()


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

    await account.anonymize()
    assert order == ["tables", "infobase"]


@pytest.mark.asyncio
async def test_anonymize_keeps_the_ia_link_when_the_tables_fail(monkeypatch):
    account = OpenLibraryAccount(_key="/people/testuser")
    deleted = []
    monkeypatch.setattr(OpenLibraryAccount, "_delete_infobase_data", lambda self: deleted.append(True))
    monkeypatch.setattr(OpenLibraryAccount, "_anonymize_tables", AsyncMock(side_effect=RuntimeError("db down")))

    with pytest.raises(RuntimeError):
        await account.anonymize()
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
