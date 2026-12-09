"""OAuth2 client for obtaining scoped bearer tokens from Archive.org.

Open Library authorizes lending (and, in future, the BookReader) on a patron's
behalf. Historically it did so with the patron's general-purpose Archive.org S3
keys, which grant full account access. This client replaces that with a
``scope=openlibrary`` OAuth2 bearer token: a short-lived credential that cannot
escalate into a general Archive.org session.

It is a standard RFC 6749 client of the public ``access_token.php`` token
endpoint. Open Library only *passes* ``scope=openlibrary``; what the scope
permits is enforced by the Archive.org backend that mints the token, not here.

The feature is dormant until it is configured (``setup``) and
``config_scoped_bearer_enabled`` is true; callers fall back to the S3-key path
otherwise.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

import requests

logger = logging.getLogger("openlibrary.oauth2_client")

DEFAULT_SCOPE = "openlibrary"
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
# Open Library's custodial Archive.org S3 keys, as {"s3_key": ..., "s3_secret": ...}.
config_oauth2_custodian_s3: dict | None = None
config_scoped_bearer_enabled: bool = False
config_http_request_timeout: float | None = None


def setup(config):
    """Initialize module config from the Open Library config."""
    global config_oauth2_token_url, config_oauth2_custodian_s3
    global config_scoped_bearer_enabled, config_http_request_timeout

    config_oauth2_token_url = config.get("ia_oauth2_token_url", DEFAULT_TOKEN_URL)
    # Reuse the existing OL<->IA custodial auth keys unless a dedicated pair is set.
    config_oauth2_custodian_s3 = config.get("ia_oauth2_custodian_s3") or config.get("ia_ol_xauth_s3")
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
# and a configuration error (RuntimeError, e.g. missing custodial keys).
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


def _custodian_auth_header() -> dict:
    """Open Library's custodial credential, as a LOW Authorization header.

    Matches how Open Library sends its other custodial S3 keys to Archive.org
    (see ``core.lending`` metadata writes).
    """
    if not config_oauth2_custodian_s3:
        raise RuntimeError("config value ia_oauth2_custodian_s3 / ia_ol_xauth_s3 is not present")
    access = config_oauth2_custodian_s3["s3_key"]
    secret = config_oauth2_custodian_s3["s3_secret"]
    return {"authorization": f"LOW {access}:{secret}"}


def _request_token(grant_type: str, *, custodial_auth: bool, **fields) -> TokenResponse:
    """POST a form-encoded grant to access_token.php and parse the response.

    ``custodial_auth`` sends Open Library's custodial credential as a LOW header;
    the refresh grant omits it because the refresh token is itself the credential.

    Returns a TokenResponse on HTTP 200, raises OAuth2TokenError on the RFC 6749
    400 error response.
    """
    if not config_oauth2_token_url:
        raise RuntimeError("oauth2_client.setup() has not been called")

    data = {"grant_type": grant_type, **fields}
    headers = _custodian_auth_header() if custodial_auth else {}
    requested_at = time.time()
    response = requests.post(
        config_oauth2_token_url,
        data=data,
        headers=headers,
        timeout=config_http_request_timeout or DEFAULT_TIMEOUT_SECONDS,
    )

    if response.status_code == 400:
        try:
            body = response.json()
        except ValueError:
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


def request_token_password(username: str, password: str, scope: str = DEFAULT_SCOPE) -> TokenResponse:
    """Obtain a scoped token for a patron via the password grant.

    ``username`` is the patron's Archive.org email. Returns access + refresh
    tokens; the refresh token is stored to renew the access token on expiry
    without re-collecting the password. Only the password and authorization_code
    grants issue a refresh token.
    """
    return _request_token("password", custodial_auth=True, scope=scope, username=username, password=password)


def refresh_access_token(refresh_token: str) -> TokenResponse:
    """Renew an access token from a stored refresh token.

    The refresh token is the only field sent; its scope and subject are carried
    in the signed token itself. The refresh grant returns an access token only
    (no new refresh token), so the stored refresh token is reused for its full
    lifetime. The refresh token is not rotated and cannot be revoked server-side
    (a stateless JWT): it keeps working across a patron password change until it
    expires or the account is locked/deleted.
    """
    return _request_token("refresh_token", custodial_auth=False, refresh_token=refresh_token)


def request_token_otp_redeem(email: str, otp_token: str, scope: str = DEFAULT_SCOPE) -> TokenResponse:
    """Obtain a scoped token for an OTP (passwordless) login.

    The OTP login has no password, so the password grant cannot cover it. This
    is a mocked/TODO path until the Archive.org backend adds an ``otp_redeem``
    grant; the field names here are provisional. It already passes
    ``scope=openlibrary`` so the contract is correct when the backend lands.
    """
    # TODO(#15059): finalize otp_redeem fields once backend support exists.
    return _request_token("otp_redeem", custodial_auth=True, scope=scope, email=email, otp_token=otp_token)


def access_token_from_refresh(refresh_token: str) -> str | None:
    """Trade a stored refresh token for a fresh access token for a loan.

    Returns None (rather than raising) on any token-request failure -- a rejected
    token, a network error, a non-400 HTTP error, or a malformed response -- so
    the caller falls back to the S3-key path instead of 500-ing the loan.
    """
    try:
        return refresh_access_token(refresh_token).access_token
    except TOKEN_REQUEST_ERRORS as e:
        logger.warning("refresh token exchange failed (%s); falling back to s3", getattr(e, "error", None) or type(e).__name__)
        return None


async def access_token_from_refresh_async(refresh_token: str) -> str | None:
    """Async wrapper for access_token_from_refresh.

    The token call is a blocking ``requests`` round-trip; run it off the event
    loop so it does not stall the async borrow path.
    """
    return await asyncio.to_thread(access_token_from_refresh, refresh_token)
