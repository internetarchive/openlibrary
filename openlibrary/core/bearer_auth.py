"""OAuth2 bearer-token authentication for Open Library APIs (PROOF OF CONCEPT).

Open Library acts as an OAuth2 **resource server**: an API caller presents an
``Authorization: Bearer <token>`` credential, we validate it, resolve it to an
Open Library patron, and authorize the request against the token's scopes. This
sits *alongside* the existing S3 keys and session cookie as a third, DRY auth
credential — see ``openlibrary/utils/request_context.py`` for the single seam
that all APIs flow through.

The token **issuer is pluggable**: it may be Archive.org (OL validates
IA-issued tokens), an OL-native authorization server (#11814), or any other
trusted issuer. Validation strategy (local JWT/JWKS verify vs. RFC 7662
introspection) and the patron-resolution strategy are both configured per
issuer. Everything fails **closed**: an unknown issuer, bad signature, expired
token, wrong audience, or unresolvable patron yields ``None``.

This module is a prototype. See ``docs/design/oauth2-resource-server.md`` for
the design note, the two issuer models, and what productionizing requires.

Config lives under ``config.oauth2_resource_server`` — see
``conf/oauth2_resource_server.example.yml``.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

import requests

from infogami import config
from openlibrary.core import cache

logger = logging.getLogger("openlibrary.bearer_auth")

# A validated token is cached briefly so repeated calls in a burst (a client
# paging an API) don't re-hit JWKS/introspection every request. Keep it short:
# it is the window in which a revoked token still works. Keyed by a hash of the
# raw token so the token itself never lands in memcache.
_VALIDATION_CACHE_TTL = 60

# Scope -> capability mapping (STUB). Real scopes are issuer-defined; this is
# a least-privilege demonstration. A token carrying "openlibrary:write" (or a
# broader scope that implies it) is authorized for write capabilities.
SCOPE_CAPABILITIES: dict[str, set[str]] = {
    "openlibrary:read": {"read"},
    "openlibrary:write": {"read", "write"},
    "openlibrary:import": {"read", "write", "import"},
    # IA may mint its own scope names; map the ones we trust here.
    "archive.org:patron": {"read"},
}


class BearerAuthError(Exception):
    """Base for bearer-auth failures. Callers fail closed on any of these."""


class UnknownIssuerError(BearerAuthError):
    pass


class TokenValidationError(BearerAuthError):
    pass


@dataclass(frozen=True)
class BearerClaims:
    """The validated, trusted claims extracted from a bearer token."""

    issuer: str
    subject: str
    scopes: tuple[str, ...] = ()
    audience: tuple[str, ...] = ()
    expires_at: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class BearerIdentity:
    """The resolved Open Library identity for a validated bearer token.

    ``username`` is the OL patron (without the ``/people/`` prefix);
    ``capabilities`` is the scope-derived permission set used for coarse
    authorization at the endpoints that opt in.
    """

    username: str
    capabilities: frozenset[str]
    claims: BearerClaims

    @property
    def user_key(self) -> str:
        return f"/people/{self.username}"

    def has_capability(self, capability: str) -> bool:
        return capability in self.capabilities


# --------------------------------------------------------------------------- #
# Minimal JWT handling (no hard dependency on PyJWT).
#
# HS256 verification is implemented natively on the stdlib so the PoC and its
# tests run with zero new dependencies and no network. RS256/ES256 (the real
# IA/OL-issuer case, which needs JWKS) is delegated to PyJWT *if installed*,
# and fails closed with a clear log line if it is not — productionizing adds
# ``PyJWT[crypto]`` to requirements.
# --------------------------------------------------------------------------- #


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def _peek_unverified(token: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Decode header+payload WITHOUT verifying — only to read ``iss``/``kid``
    so we can select the right issuer config. Never trust these values."""
    try:
        header_b64, payload_b64, _sig = token.split(".")
        header = json.loads(_b64url_decode(header_b64))
        payload = json.loads(_b64url_decode(payload_b64))
        return header, payload
    except (ValueError, json.JSONDecodeError) as e:
        raise TokenValidationError(f"Malformed JWT: {e}") from e


def _verify_hs256(token: str, secret: str) -> dict[str, Any]:
    header_b64, payload_b64, sig_b64 = token.split(".")
    header = json.loads(_b64url_decode(header_b64))
    if header.get("alg") != "HS256":
        raise TokenValidationError(f"Unexpected alg {header.get('alg')!r} for HS256 issuer")
    signing_input = f"{header_b64}.{payload_b64}".encode()
    expected = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(expected, _b64url_decode(sig_b64)):
        raise TokenValidationError("Bad HS256 signature")
    return json.loads(_b64url_decode(payload_b64))


def _verify_jwks(token: str, issuer: IssuerConfig) -> dict[str, Any]:
    """RS256/ES256 verification against a JWKS endpoint, via PyJWT if present."""
    try:
        import jwt
        from jwt import PyJWKClient
    except ImportError:
        logger.warning("bearer_auth: JWKS validation needs PyJWT[crypto]; failing closed for issuer %s", issuer.issuer)
        raise TokenValidationError("JWKS validation unavailable (PyJWT not installed)") from None

    jwk_client = PyJWKClient(issuer.jwks_uri, cache_keys=True)
    signing_key = jwk_client.get_signing_key_from_jwt(token)
    return jwt.decode(
        token,
        signing_key.key,
        algorithms=list(issuer.algorithms),
        audience=issuer.audience or None,
        issuer=issuer.issuer,
        options={"require": ["exp", "sub"]},
    )


# --------------------------------------------------------------------------- #
# Issuer configuration & the pluggable validators.
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class IssuerConfig:
    """One trusted token issuer and how to validate its tokens."""

    issuer: str
    method: str  # "jwt_hs256" | "jwt_jwks" | "introspection"
    audience: str | None = None
    # jwt_jwks
    jwks_uri: str | None = None
    algorithms: tuple[str, ...] = ("RS256",)
    # jwt_hs256 (dev/symmetric issuers only)
    hs256_secret: str | None = None
    # introspection (RFC 7662)
    introspection_endpoint: str | None = None
    introspection_auth: tuple[str, str] | None = None  # (client_id, client_secret)
    # patron resolution
    subject_type: str = "ol_username"  # "ol_username" | "ia_itemname" | "email"
    subject_claim: str = "sub"

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> IssuerConfig:
        auth = d.get("introspection_auth")
        return cls(
            issuer=d["issuer"],
            method=d["method"],
            audience=d.get("audience"),
            jwks_uri=d.get("jwks_uri"),
            algorithms=tuple(d.get("algorithms", ("RS256",))),
            hs256_secret=d.get("hs256_secret"),
            introspection_endpoint=d.get("introspection_endpoint"),
            introspection_auth=(auth["client_id"], auth["client_secret"]) if auth else None,
            subject_type=d.get("subject_type", "ol_username"),
            subject_claim=d.get("subject_claim", "sub"),
        )


def _load_issuers() -> dict[str, IssuerConfig]:
    """Build the issuer registry from infogami config. Empty when unconfigured,
    which keeps bearer auth entirely dormant (no behavior change) until an
    operator opts in."""
    raw = config.get("oauth2_resource_server") or {}
    issuers = {}
    for entry in raw.get("issuers", []):
        try:
            issuer = IssuerConfig.from_dict(entry)
            issuers[issuer.issuer] = issuer
        except (KeyError, TypeError) as e:
            logger.error("bearer_auth: skipping malformed issuer config %r: %s", entry, e)
    return issuers


def _check_audience(claim_aud: Any, expected: str | None) -> tuple[str, ...]:
    """Normalize and enforce the audience claim. If the issuer config names an
    expected audience, the token MUST carry it (fail closed); otherwise we just
    normalize whatever is present."""
    if claim_aud is None:
        auds: tuple[str, ...] = ()
    elif isinstance(claim_aud, str):
        auds = (claim_aud,)
    else:
        auds = tuple(claim_aud)
    if expected and expected not in auds:
        raise TokenValidationError(f"Token audience {auds} does not include {expected!r}")
    return auds


def _validate_jwt(token: str, issuers: dict[str, IssuerConfig]) -> BearerClaims:
    _header, unverified = _peek_unverified(token)
    iss = unverified.get("iss")
    if not iss or iss not in issuers:
        raise UnknownIssuerError(f"Untrusted or missing issuer {iss!r}")
    issuer = issuers[iss]

    if issuer.method == "jwt_hs256":
        if not issuer.hs256_secret:
            raise TokenValidationError("jwt_hs256 issuer missing hs256_secret")
        payload = _verify_hs256(token, issuer.hs256_secret)
    elif issuer.method == "jwt_jwks":
        payload = _verify_jwks(token, issuer)
    else:
        raise TokenValidationError(f"Issuer {iss} is not a JWT issuer")

    # exp is enforced natively for HS256 (PyJWT already does it for JWKS).
    exp = payload.get("exp")
    if exp is not None and time.time() >= float(exp):
        raise TokenValidationError("Token expired")

    auds = _check_audience(payload.get("aud"), issuer.audience)
    subject = payload.get(issuer.subject_claim)
    if not subject:
        raise TokenValidationError(f"Token missing subject claim {issuer.subject_claim!r}")

    return BearerClaims(
        issuer=iss,
        subject=str(subject),
        scopes=_parse_scopes(payload.get("scope") or payload.get("scp")),
        audience=auds,
        expires_at=int(exp) if exp is not None else None,
        raw=payload,
    )


def _validate_introspection(token: str, issuers: dict[str, IssuerConfig]) -> BearerClaims:
    """RFC 7662 introspection. We cannot read ``iss`` from an opaque token, so
    every introspection issuer is tried until one reports the token active; the
    issuer whose endpoint validated it is authoritative."""
    for issuer in issuers.values():
        if issuer.method != "introspection" or not issuer.introspection_endpoint:
            continue
        try:
            resp = requests.post(
                issuer.introspection_endpoint,
                data={"token": token, "token_type_hint": "access_token"},
                auth=issuer.introspection_auth,
                timeout=5,
            )
            resp.raise_for_status()
            result = resp.json()
        except (requests.RequestException, ValueError) as e:
            logger.warning("bearer_auth: introspection at %s failed: %s", issuer.introspection_endpoint, e)
            continue

        if not result.get("active"):
            continue

        auds = _check_audience(result.get("aud"), issuer.audience)
        subject = result.get(issuer.subject_claim)
        if not subject:
            continue
        return BearerClaims(
            issuer=result.get("iss") or issuer.issuer,
            subject=str(subject),
            scopes=_parse_scopes(result.get("scope")),
            audience=auds,
            expires_at=result.get("exp"),
            raw=result,
        )
    raise TokenValidationError("No introspection issuer accepted the token")


def _parse_scopes(scope: Any) -> tuple[str, ...]:
    if not scope:
        return ()
    if isinstance(scope, str):
        return tuple(scope.split())
    return tuple(scope)


def _looks_like_jwt(token: str) -> bool:
    return token.count(".") == 2


def validate_token(token: str, issuers: dict[str, IssuerConfig] | None = None) -> BearerClaims:
    """Validate a bearer token against the configured issuers.

    Raises ``BearerAuthError`` (fail closed). JWT-shaped tokens go through
    local/JWKS verification; opaque tokens go through introspection.
    """
    issuers = _load_issuers() if issuers is None else issuers
    if not issuers:
        raise UnknownIssuerError("No OAuth2 issuers configured")
    if _looks_like_jwt(token):
        return _validate_jwt(token, issuers)
    return _validate_introspection(token, issuers)


# --------------------------------------------------------------------------- #
# Patron resolution & the public entry point.
# --------------------------------------------------------------------------- #


def resolve_patron(claims: BearerClaims, issuers: dict[str, IssuerConfig]) -> str | None:
    """Map validated claims to an Open Library username, per the issuer's
    ``subject_type``. Returns the bare username, or None if no linked/active
    OL patron exists (fail closed)."""
    from openlibrary.accounts.model import OpenLibraryAccount

    issuer = issuers.get(claims.issuer)
    subject_type = issuer.subject_type if issuer else "ol_username"

    account = None
    if subject_type == "ol_username":
        account = OpenLibraryAccount.get_by_username(claims.subject)
    elif subject_type == "ia_itemname":
        # IA-issued token: subject is the IA screenname/itemname linked on the
        # OL account (``internetarchive_itemname``).
        itemname = claims.subject if claims.subject.startswith("@") else f"@{claims.subject}"
        account = OpenLibraryAccount.get_by_link(itemname)
    elif subject_type == "email":
        account = OpenLibraryAccount.get_by_email(claims.subject)

    if not account:
        logger.info("bearer_auth: no OL patron for subject %r (%s) from %s", claims.subject, subject_type, claims.issuer)
        return None
    if getattr(account, "status", "active") != "active":
        logger.info("bearer_auth: OL patron %s is not active", account.username)
        return None
    return account.username


def capabilities_for(scopes: tuple[str, ...]) -> frozenset[str]:
    """Scope -> capability mapping (stub)."""
    caps: set[str] = set()
    for scope in scopes:
        caps |= SCOPE_CAPABILITIES.get(scope, set())
    return frozenset(caps)


def _token_cache_key(token: str) -> str:
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return f"bearer-auth:{digest}"


def authenticate_bearer_token(token: str) -> BearerIdentity | None:
    """The DRY entry point: validate a bearer token, resolve the OL patron, and
    return a ``BearerIdentity`` — or ``None`` on any failure (fail closed).

    This is what the request-context seam calls so every API, FastAPI or
    web.py, accepts bearer tokens without per-endpoint wiring.
    """
    if not token:
        return None

    issuers = _load_issuers()
    if not issuers:
        return None

    cache_key = _token_cache_key(token)
    try:
        mc = cache.get_memcache()
        cached = mc.get(cache_key)
    except Exception:  # noqa: BLE001 - cache is best-effort
        mc = None
        cached = None
    if cached:
        return BearerIdentity(
            username=cached["username"],
            capabilities=frozenset(cached["capabilities"]),
            claims=BearerClaims(**cached["claims"]),
        )

    try:
        claims = validate_token(token, issuers)
    except BearerAuthError as e:
        logger.info("bearer_auth: token rejected: %s", e)
        return None
    except Exception:
        logger.exception("bearer_auth: unexpected validation error")
        return None

    username = resolve_patron(claims, issuers)
    if not username:
        return None

    identity = BearerIdentity(
        username=username,
        capabilities=capabilities_for(claims.scopes),
        claims=claims,
    )

    if mc is not None:
        # Cache no longer than the token's own remaining life, capped.
        ttl = _VALIDATION_CACHE_TTL
        if claims.expires_at:
            ttl = max(0, min(ttl, int(claims.expires_at - time.time())))
        if ttl:
            with contextlib.suppress(Exception):
                mc.set(
                    cache_key,
                    {
                        "username": identity.username,
                        "capabilities": list(identity.capabilities),
                        "claims": {
                            "issuer": claims.issuer,
                            "subject": claims.subject,
                            "scopes": claims.scopes,
                            "audience": claims.audience,
                            "expires_at": claims.expires_at,
                            "raw": {},
                        },
                    },
                    expires=ttl,
                )

    return identity
