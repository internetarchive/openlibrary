"""OAuth2 client for obtaining scoped bearer tokens from Archive.org.

Open Library authorizes lending (and, in future, the BookReader) on a patron's
behalf. Historically it did so with the patron's general-purpose Archive.org S3
keys, which grant full account access. This client replaces that with a
``scope=openlibrary`` OAuth2 bearer token: a short-lived credential that cannot
escalate into a general Archive.org session.

The patron's refresh token is obtained at login from Archive.org's xauthn
``op=issue_key`` response (alongside the S3 keypair). This client only exchanges
that refresh token for a short-lived access token, via the RFC 6749
``refresh_token`` grant against the public ``access_token.php`` endpoint. The
``scope=openlibrary`` subject and scope are carried inside the signed token and
enforced by Archive.org, not here.

The feature is dormant until it is configured (``setup``) and
``config_scoped_bearer_enabled`` is true; callers fall back to the S3-key path
otherwise.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass

import requests

logger = logging.getLogger("openlibrary.oauth2_client")

DEFAULT_TOKEN_URL = "https://archive.org/services/oauth2/access_token.php"

# Floor on the token-endpoint request timeout, so an unresponsive endpoint never
# hangs login or a loan when http_request_timeout is unconfigured.
DEFAULT_TIMEOUT_SECONDS = 10

# Cookie holding the patron's encrypted refresh token, stored the same way as
# the "s3" cookie (see openlibrary.accounts.model.encrypt_token).
REFRESH_TOKEN_COOKIE = "ia_refresh"

# Treat a token as expired this many seconds before its nominal expiry, so a
# loan never fires with a token that dies mid-request.
EXPIRY_SAFETY_MARGIN_SECONDS = 30

config_oauth2_token_url: str | None = None
config_scoped_bearer_enabled: bool = False
config_http_request_timeout: float | None = None


def setup(config):
    """Initialize module config from the Open Library config."""
    global config_oauth2_token_url, config_scoped_bearer_enabled, config_http_request_timeout

    config_oauth2_token_url = config.get("ia_oauth2_token_url", DEFAULT_TOKEN_URL)
    config_scoped_bearer_enabled = bool(config.get("use_scoped_bearer_loans", False))
    config_http_request_timeout = config.get("http_request_timeout")


class OAuth2TokenError(Exception):
    """An RFC 6749 token-endpoint error response (always HTTP 400)."""

    def __init__(self, error: str, error_description: str = ""):
        self.error = error
        self.error_description = error_description
        super().__init__(f"{error}: {error_description}" if error_description else error)


# Every way a token request can fail that a best-effort caller must survive:
# the RFC 6749 400 error; network errors (timeout/connection); a non-400 HTTP
# error (raise_for_status); a malformed 200 body (bad JSON, or valid JSON of the
# wrong shape -- a list/string -- hence TypeError as well as ValueError/KeyError);
# and a configuration error (RuntimeError, e.g. setup() not called).
TOKEN_REQUEST_ERRORS = (OAuth2TokenError, requests.RequestException, ValueError, KeyError, TypeError, RuntimeError)


@dataclass
class TokenResponse:
    access_token: str
    token_type: str
    expires_in: int
    refresh_token: str | None
    obtained_at: float

    def is_expired(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        return now >= self.obtained_at + self.expires_in - EXPIRY_SAFETY_MARGIN_SECONDS


def _request_token(grant_type: str, **fields) -> TokenResponse:
    """POST a form-encoded grant to access_token.php and parse the response.

    Returns a TokenResponse on HTTP 200, raises OAuth2TokenError on the RFC 6749
    400 error response.
    """
    if not config_oauth2_token_url:
        raise RuntimeError("oauth2_client.setup() has not been called")

    data = {"grant_type": grant_type, **fields}
    requested_at = time.time()
    response = requests.post(
        config_oauth2_token_url,
        data=data,
        timeout=config_http_request_timeout or DEFAULT_TIMEOUT_SECONDS,
    )

    if response.status_code == 400:
        try:
            body = response.json()
        except ValueError:
            raise OAuth2TokenError("invalid_request", response.text)
        # Valid JSON of the wrong shape (a list/string) would make .get() raise
        # AttributeError, which is not in TOKEN_REQUEST_ERRORS and would escape
        # the loan's fall-back-to-s3 guard; the 200 path guards the same shape.
        if not isinstance(body, dict):
            raise OAuth2TokenError("invalid_request", response.text)
        raise OAuth2TokenError(body.get("error", "invalid_request"), body.get("error_description", ""))

    response.raise_for_status()
    body = response.json()
    return TokenResponse(
        access_token=body["access_token"],
        token_type=body.get("token_type", "Bearer"),
        expires_in=int(body.get("expires_in", 3600)),
        refresh_token=body.get("refresh_token"),
        obtained_at=requested_at,
    )


def refresh_access_token(refresh_token: str) -> TokenResponse:
    """Renew an access token from a stored refresh token.

    The refresh token is the only field sent; its scope and subject are carried
    in the signed token itself. The refresh grant returns an access token only
    (no new refresh token), so the stored refresh token is reused for its full
    lifetime. The refresh token is not rotated and cannot be revoked server-side
    (a stateless JWT): it keeps working across a patron password change until it
    expires or the account is locked/deleted.
    """
    return _request_token("refresh_token", refresh_token=refresh_token)


# Process-local cache of exchanged access tokens, keyed by a hash of the refresh
# token (never the token itself). A patron opening a book hits /borrow on every
# view (read/borrow/browse), so without this each one would re-exchange at the
# token endpoint; instead the access token is reused until shortly before it
# expires. An OrderedDict bounds it: the oldest entry is evicted once it is full,
# so a long-lived worker under sustained distinct-patron traffic can't grow it
# without limit even when every entry is still valid.
_access_token_cache: OrderedDict[str, TokenResponse] = OrderedDict()
_ACCESS_TOKEN_CACHE_MAX = 10_000


def access_token_from_refresh(refresh_token: str) -> str | None:
    """Trade a stored refresh token for a fresh access token for a loan.

    Reuses a cached access token while it is still valid; otherwise exchanges the
    refresh token and caches the result. Returns None (rather than raising) on
    any token-request failure -- a rejected token, a network error, a non-400
    HTTP error, or a malformed response -- so the caller falls back to the S3-key
    path instead of 500-ing the loan. Failures are not cached.
    """
    key = hashlib.sha256(refresh_token.encode("utf-8")).hexdigest()
    if (cached := _access_token_cache.get(key)) is not None and not cached.is_expired():
        return cached.access_token

    try:
        response = refresh_access_token(refresh_token)
    except TOKEN_REQUEST_ERRORS as e:
        logger.warning("refresh token exchange failed (%s); falling back to s3", getattr(e, "error", None) or type(e).__name__)
        return None

    _access_token_cache[key] = response
    _access_token_cache.move_to_end(key)
    while len(_access_token_cache) > _ACCESS_TOKEN_CACHE_MAX:
        _access_token_cache.popitem(last=False)
    return response.access_token


async def access_token_from_refresh_async(refresh_token: str) -> str | None:
    """Async wrapper for access_token_from_refresh.

    The token call is a blocking ``requests`` round-trip; run it off the event
    loop so it does not stall the async borrow path.
    """
    return await asyncio.to_thread(access_token_from_refresh, refresh_token)
