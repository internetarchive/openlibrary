"""Tests for the OAuth2 bearer-token auth PoC (openlibrary/core/bearer_auth.py)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

import pytest

from openlibrary.core import bearer_auth
from openlibrary.core.bearer_auth import (
    BearerClaims,
    IssuerConfig,
    UnknownIssuerError,
    authenticate_bearer_token,
    capabilities_for,
    resolve_patron,
    validate_token,
)

HS256_SECRET = "dev-secret"
OL_ISSUER = "https://openlibrary.org"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def make_jwt(payload: dict, secret: str = HS256_SECRET, alg: str = "HS256") -> str:
    """Mint an HS256 JWT natively (no PyJWT dependency in tests)."""
    header = {"alg": alg, "typ": "JWT"}
    header_b64 = _b64url(json.dumps(header).encode())
    payload_b64 = _b64url(json.dumps(payload).encode())
    signing_input = f"{header_b64}.{payload_b64}".encode()
    sig = hmac.new(secret.encode(), signing_input, hashlib.sha256).digest()
    return f"{header_b64}.{payload_b64}.{_b64url(sig)}"


@pytest.fixture
def hs256_issuer() -> dict[str, IssuerConfig]:
    cfg = IssuerConfig(
        issuer=OL_ISSUER,
        method="jwt_hs256",
        hs256_secret=HS256_SECRET,
        audience=OL_ISSUER,
        subject_type="ol_username",
    )
    return {cfg.issuer: cfg}


def _valid_payload(**overrides) -> dict:
    payload = {
        "iss": OL_ISSUER,
        "sub": "alice",
        "aud": OL_ISSUER,
        "scope": "openlibrary:read openlibrary:write",
        "exp": int(time.time()) + 3600,
    }
    payload.update(overrides)
    return payload


# --------------------------------------------------------------------------- #
# validate_token
# --------------------------------------------------------------------------- #


def test_valid_hs256_token(hs256_issuer):
    claims = validate_token(make_jwt(_valid_payload()), hs256_issuer)
    assert claims.issuer == OL_ISSUER
    assert claims.subject == "alice"
    assert claims.scopes == ("openlibrary:read", "openlibrary:write")
    assert OL_ISSUER in claims.audience


def test_no_issuers_configured():
    with pytest.raises(UnknownIssuerError):
        validate_token(make_jwt(_valid_payload()), {})


def test_unknown_issuer(hs256_issuer):
    token = make_jwt(_valid_payload(iss="https://evil.example"))
    with pytest.raises(UnknownIssuerError):
        validate_token(token, hs256_issuer)


def test_bad_signature(hs256_issuer):
    token = make_jwt(_valid_payload(), secret="wrong-secret")
    with pytest.raises(bearer_auth.TokenValidationError):
        validate_token(token, hs256_issuer)


def test_expired_token(hs256_issuer):
    token = make_jwt(_valid_payload(exp=int(time.time()) - 10))
    with pytest.raises(bearer_auth.TokenValidationError):
        validate_token(token, hs256_issuer)


def test_wrong_audience(hs256_issuer):
    token = make_jwt(_valid_payload(aud="https://someone-else.example"))
    with pytest.raises(bearer_auth.TokenValidationError):
        validate_token(token, hs256_issuer)


def test_missing_subject(hs256_issuer):
    payload = _valid_payload()
    del payload["sub"]
    with pytest.raises(bearer_auth.TokenValidationError):
        validate_token(make_jwt(payload), hs256_issuer)


def test_malformed_token(hs256_issuer):
    with pytest.raises(bearer_auth.TokenValidationError):
        validate_token("not.a.jwt", hs256_issuer)


def test_alg_mismatch_rejected(hs256_issuer):
    # A token claiming a different alg must not verify against the HS256 path.
    token = make_jwt(_valid_payload(), alg="none")
    with pytest.raises(bearer_auth.TokenValidationError):
        validate_token(token, hs256_issuer)


# --------------------------------------------------------------------------- #
# scope -> capability
# --------------------------------------------------------------------------- #


def test_capabilities_read_only():
    assert capabilities_for(("openlibrary:read",)) == frozenset({"read"})


def test_capabilities_write_implies_read():
    assert capabilities_for(("openlibrary:write",)) == frozenset({"read", "write"})


def test_capabilities_unknown_scope_ignored():
    assert capabilities_for(("bogus:scope",)) == frozenset()


def test_capabilities_empty():
    assert capabilities_for(()) == frozenset()


# --------------------------------------------------------------------------- #
# patron resolution
# --------------------------------------------------------------------------- #


class _FakeAccount:
    def __init__(self, username, status="active"):
        self.username = username
        self.status = status


def _claims(subject="alice", issuer=OL_ISSUER) -> BearerClaims:
    return BearerClaims(issuer=issuer, subject=subject)


def test_resolve_patron_ol_username(monkeypatch, hs256_issuer):
    monkeypatch.setattr(
        "openlibrary.accounts.model.OpenLibraryAccount.get_by_username",
        classmethod(lambda cls, u: _FakeAccount(u)),
    )
    assert resolve_patron(_claims("alice"), hs256_issuer) == "alice"


def test_resolve_patron_none_when_no_account(monkeypatch, hs256_issuer):
    monkeypatch.setattr(
        "openlibrary.accounts.model.OpenLibraryAccount.get_by_username",
        classmethod(lambda cls, u: None),
    )
    assert resolve_patron(_claims("ghost"), hs256_issuer) is None


def test_resolve_patron_none_when_inactive(monkeypatch, hs256_issuer):
    monkeypatch.setattr(
        "openlibrary.accounts.model.OpenLibraryAccount.get_by_username",
        classmethod(lambda cls, u: _FakeAccount(u, status="deleted")),
    )
    assert resolve_patron(_claims("alice"), hs256_issuer) is None


def test_resolve_patron_ia_itemname(monkeypatch):
    issuers = {
        "https://archive.org": IssuerConfig(
            issuer="https://archive.org",
            method="jwt_jwks",
            subject_type="ia_itemname",
        )
    }
    captured = {}

    def fake_get_by_link(cls, link):
        captured["link"] = link
        return _FakeAccount("alice")

    monkeypatch.setattr(
        "openlibrary.accounts.model.OpenLibraryAccount.get_by_link",
        classmethod(fake_get_by_link),
    )
    assert resolve_patron(_claims("alice-ia", issuer="https://archive.org"), issuers) == "alice"
    # bare subject gets the IA "@" prefix for the itemname link lookup
    assert captured["link"] == "@alice-ia"


# --------------------------------------------------------------------------- #
# authenticate_bearer_token (end to end, no network)
# --------------------------------------------------------------------------- #


class _NoCache:
    """Memcache stand-in that stores nothing, to exercise the uncached path."""

    def get(self, key):
        return None

    def set(self, key, value, expires=None):
        return None


@pytest.fixture
def configured(monkeypatch):
    """Configure one HS256 issuer and a no-op cache."""
    monkeypatch.setattr(
        bearer_auth.config,
        "get",
        lambda key, default=None: (
            {
                "issuers": [
                    {
                        "issuer": OL_ISSUER,
                        "method": "jwt_hs256",
                        "hs256_secret": HS256_SECRET,
                        "audience": OL_ISSUER,
                        "subject_type": "ol_username",
                    }
                ]
            }
            if key == "oauth2_resource_server"
            else default
        ),
    )
    monkeypatch.setattr(bearer_auth.cache, "get_memcache", _NoCache)


def test_authenticate_happy_path(monkeypatch, configured):
    monkeypatch.setattr(
        "openlibrary.accounts.model.OpenLibraryAccount.get_by_username",
        classmethod(lambda cls, u: _FakeAccount(u)),
    )
    identity = authenticate_bearer_token(make_jwt(_valid_payload()))
    assert identity is not None
    assert identity.username == "alice"
    assert identity.user_key == "/people/alice"
    assert identity.has_capability("write")
    assert identity.has_capability("read")


def test_authenticate_rejects_bad_token(configured):
    assert authenticate_bearer_token(make_jwt(_valid_payload(), secret="nope")) is None


def test_authenticate_none_when_patron_unresolved(monkeypatch, configured):
    monkeypatch.setattr(
        "openlibrary.accounts.model.OpenLibraryAccount.get_by_username",
        classmethod(lambda cls, u: None),
    )
    assert authenticate_bearer_token(make_jwt(_valid_payload())) is None


def test_authenticate_empty_token_is_none():
    assert authenticate_bearer_token("") is None


def test_authenticate_dormant_when_unconfigured(monkeypatch):
    monkeypatch.setattr(bearer_auth.config, "get", lambda key, default=None: default)
    assert authenticate_bearer_token(make_jwt(_valid_payload())) is None
