"""Tests for the OAuth2 bearer-token seam and demo endpoints (PoC, #14962)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from openlibrary.core.bearer_auth import BearerClaims, BearerIdentity
from openlibrary.fastapi.auth import get_bearer_identity, require_capability
from openlibrary.utils import request_context
from openlibrary.utils.request_context import (
    _login_connection_as,
    _resolve_bearer,
    bearer_identity,
    set_context_from_fastapi,
    visitor,
)


def _identity(username="alice", caps=frozenset({"read", "write"})) -> BearerIdentity:
    return BearerIdentity(
        username=username,
        capabilities=caps,
        claims=BearerClaims(issuer="https://openlibrary.org", subject=username, scopes=("openlibrary:write",)),
    )


# --------------------------------------------------------------------------- #
# _resolve_bearer
# --------------------------------------------------------------------------- #


def test_resolve_bearer_none_without_header():
    assert _resolve_bearer(None) is None


def test_resolve_bearer_ignores_non_bearer_scheme():
    # S3 keys use "LOW access:secret" — must not be touched by the bearer path.
    assert _resolve_bearer("LOW access:secret") is None
    assert _resolve_bearer("Basic abc123") is None


def test_resolve_bearer_empty_token():
    assert _resolve_bearer("Bearer   ") is None


def test_resolve_bearer_valid(monkeypatch):
    monkeypatch.setattr(
        "openlibrary.core.bearer_auth.authenticate_bearer_token",
        lambda token: _identity() if token == "good-token" else None,
    )
    identity = _resolve_bearer("Bearer good-token")
    assert identity is not None
    assert identity.username == "alice"


def test_resolve_bearer_case_insensitive_scheme(monkeypatch):
    monkeypatch.setattr(
        "openlibrary.core.bearer_auth.authenticate_bearer_token",
        lambda token: _identity(),
    )
    assert _resolve_bearer("bearer good-token") is not None


def test_resolve_bearer_never_raises(monkeypatch):
    def boom(token):
        raise RuntimeError("validation exploded")

    monkeypatch.setattr("openlibrary.core.bearer_auth.authenticate_bearer_token", boom)
    assert _resolve_bearer("Bearer x") is None


# --------------------------------------------------------------------------- #
# _login_connection_as
# --------------------------------------------------------------------------- #


def test_login_connection_mints_session_token(monkeypatch):
    monkeypatch.setattr(
        "openlibrary.accounts.model.generate_login_code_for_user",
        lambda username: f"/people/{username},ts,salt$hash",
    )
    conn = SimpleNamespace(token=None)
    conn.set_auth_token = lambda t: setattr(conn, "token", t)
    _login_connection_as(conn, "alice")
    assert conn.token == "/people/alice,ts,salt$hash"


# --------------------------------------------------------------------------- #
# The seam: set_context_from_fastapi
# --------------------------------------------------------------------------- #


class _FakeConn:
    def __init__(self):
        self.auth_token = None

    def set_auth_token(self, token):
        self.auth_token = token


def _fake_request(headers=None, cookies=None):
    return SimpleNamespace(
        headers=headers or {},
        cookies=cookies or {},
        query_params={},
        state=SimpleNamespace(lang="en"),
    )


@pytest.fixture
def seam_env(monkeypatch):
    """Patch create_site + minting so the seam can run without infobase."""
    conn = _FakeConn()
    monkeypatch.setattr(request_context, "create_site", lambda: SimpleNamespace(_conn=conn))
    monkeypatch.setattr(
        "openlibrary.accounts.model.generate_login_code_for_user",
        lambda username: f"session-for-{username}",
    )
    return conn


def test_seam_authenticates_bearer(monkeypatch, seam_env):
    monkeypatch.setattr(
        "openlibrary.core.bearer_auth.authenticate_bearer_token",
        lambda token: _identity("alice"),
    )
    set_context_from_fastapi(_fake_request(headers={"Authorization": "Bearer tok"}))

    assert seam_env.auth_token == "session-for-alice"
    assert bearer_identity.get().username == "alice"
    assert visitor.get().user_key == "/people/alice"


def test_seam_cookie_wins_over_bearer(monkeypatch, seam_env):
    called = {"bearer": False}

    def _should_not_run(token):
        called["bearer"] = True
        return _identity()

    monkeypatch.setattr("openlibrary.core.bearer_auth.authenticate_bearer_token", _should_not_run)
    from infogami import config  # noqa: PLC0415

    cookie_name = config.get("login_cookie_name", "session")
    set_context_from_fastapi(
        _fake_request(
            headers={"Authorization": "Bearer tok"},
            cookies={cookie_name: "/people/bob,ts,hash"},
        )
    )
    # Cookie path set the token; bearer validation was never invoked.
    assert seam_env.auth_token == "/people/bob,ts,hash"
    assert bearer_identity.get() is None
    assert called["bearer"] is False


def test_seam_anonymous_when_no_credentials(seam_env):
    set_context_from_fastapi(_fake_request())
    assert seam_env.auth_token is None
    assert bearer_identity.get() is None
    assert visitor.get().user_key is None


def test_seam_anonymous_on_invalid_bearer(monkeypatch, seam_env):
    monkeypatch.setattr("openlibrary.core.bearer_auth.authenticate_bearer_token", lambda token: None)
    set_context_from_fastapi(_fake_request(headers={"Authorization": "Bearer bad"}))
    assert seam_env.auth_token is None
    assert bearer_identity.get() is None


# --------------------------------------------------------------------------- #
# FastAPI dependencies
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_require_capability_401_without_token():
    from fastapi import HTTPException  # noqa: PLC0415

    dep = require_capability("write")
    with pytest.raises(HTTPException) as exc:
        await dep(identity=None)
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_require_capability_403_without_scope():
    from fastapi import HTTPException  # noqa: PLC0415

    dep = require_capability("write")
    with pytest.raises(HTTPException) as exc:
        await dep(identity=_identity(caps=frozenset({"read"})))
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_require_capability_passes_with_scope():
    dep = require_capability("write")
    identity = await dep(identity=_identity(caps=frozenset({"read", "write"})))
    assert identity.username == "alice"


def test_get_bearer_identity_reads_contextvar():
    bearer_identity.set(_identity("carol"))
    assert get_bearer_identity().username == "carol"
    bearer_identity.set(None)
    assert get_bearer_identity() is None


# --------------------------------------------------------------------------- #
# Demo endpoints via TestClient
# --------------------------------------------------------------------------- #


@pytest.fixture
def client_with_overrides(fastapi_client):
    yield fastapi_client
    fastapi_client.app.dependency_overrides.clear()


def test_whoami_anonymous(client_with_overrides, monkeypatch):
    client_with_overrides.app.dependency_overrides[get_bearer_identity] = lambda: None
    monkeypatch.setattr("openlibrary.fastapi.oauth2_demo.get_current_user", lambda: None)
    resp = client_with_overrides.get("/api/oauth2/whoami")
    assert resp.status_code == 200
    assert resp.json() == {"authenticated": False, "auth_method": "anonymous"}


def test_whoami_bearer(client_with_overrides, monkeypatch):
    client_with_overrides.app.dependency_overrides[get_bearer_identity] = _identity
    monkeypatch.setattr(
        "openlibrary.fastapi.oauth2_demo.get_current_user",
        lambda: SimpleNamespace(key="/people/alice"),
    )
    resp = client_with_overrides.get("/api/oauth2/whoami")
    assert resp.status_code == 200
    body = resp.json()
    assert body["auth_method"] == "bearer"
    assert body["user_key"] == "/people/alice"
    assert body["oauth2"]["capabilities"] == ["read", "write"]


def test_echo_401_without_token(client_with_overrides):
    client_with_overrides.app.dependency_overrides[get_bearer_identity] = lambda: None
    resp = client_with_overrides.post("/api/oauth2/echo", json={"message": "hi"})
    assert resp.status_code == 401


def test_echo_403_without_write_scope(client_with_overrides):
    client_with_overrides.app.dependency_overrides[get_bearer_identity] = lambda: _identity(caps=frozenset({"read"}))
    resp = client_with_overrides.post("/api/oauth2/echo", json={"message": "hi"})
    assert resp.status_code == 403


def test_echo_succeeds_with_write_scope(client_with_overrides):
    client_with_overrides.app.dependency_overrides[get_bearer_identity] = lambda: _identity(caps=frozenset({"read", "write"}))
    resp = client_with_overrides.post("/api/oauth2/echo", json={"message": "hi"})
    assert resp.status_code == 200
    body = resp.json()
    assert body == {
        "ok": True,
        "echo": "hi",
        "written_by": "/people/alice",
        "capabilities": ["read", "write"],
    }
