"""Manual, human-run integration checks for scoped bearer lending (#15059).

This is NOT a unit test and is NOT meant for CI. Every check is skipped unless
``OL_INTEGRATION_TESTING=1`` is set, so an ordinary ``pytest`` run (local or
GitHub CI) collects it and skips the whole module. Run it by hand, on a machine
with Internet Archive VPN/cluster access, pointed at the **testing** cluster --
never production.

Each major component of the feature is its own test. A test SKIPs (rather than
fails) when the specific inputs it needs are absent, so you can run the subset
you have credentials for and watch each piece pass independently:

    Component                         Needs
    --------------------------------  ------------------------------------------
    config_preconditions              app config loaded (flag on, secret, url)
    seal_round_trips_with_petabox     IA_ACCESS_SECRET            (local, no net)
    bookreader_link_uses_iabearer     IA_ACCESS_SECRET            (local, no net)
    refresh_exchange_returns_token    IA_OAUTH2_TOKEN_URL + IA_REFRESH_TOKEN  (net)
    issue_key_returns_refresh_token   IA_ISSUE_KEY_EMAIL + IA_ISSUE_KEY_TOKEN (net)
    bookreader_auth_accepts_bearer    IA_BOOKREADER_AUTH_URL + IA_USERID +
                                      IA_BEARER_TOKEN + IA_ACCESS_SECRET      (net)

Run it:

    OL_INTEGRATION_TESTING=1 \
    IA_ACCESS_SECRET=... \
    IA_OAUTH2_TOKEN_URL=https://archive.org/services/oauth2/access_token.php \
    IA_REFRESH_TOKEN=... \
      pytest -v -s openlibrary/plugins/upstream/tests/test_scoped_bearer_integration.py

or, as a script (same effect):

    OL_INTEGRATION_TESTING=1 IA_ACCESS_SECRET=... \
      python openlibrary/plugins/upstream/tests/test_scoped_bearer_integration.py

Secrets and tokens come only from the environment -- nothing is hardcoded, and
no secret or patron token is printed. Supply a refresh token you already hold;
this file never mints or scrapes one.
"""

import base64
import contextlib
import hashlib
import hmac
import os

import pytest
import requests

from openlibrary.core import oauth2_client
from openlibrary.plugins.upstream import borrow

pytestmark = pytest.mark.skipif(
    os.environ.get("OL_INTEGRATION_TESTING") != "1",
    reason="manual cluster-only integration check; set OL_INTEGRATION_TESTING=1 to run (never in CI)",
)


def _env(name: str) -> str | None:
    value = os.environ.get(name)
    return value.strip() if value else None


def _secret() -> str:
    """The shared ia_access_secret, from the env or the loaded app config."""
    from infogami import config

    secret = _env("IA_ACCESS_SECRET") or getattr(config, "ia_access_secret", None)
    if not secret:
        pytest.skip("IA_ACCESS_SECRET unset and config.ia_access_secret absent")
    return str(secret)


def _petabox_unseal(secret: str, ia_userid: str, ia_bearer: str) -> str:
    """Reproduce what BookReaderAuth.php must do: re-derive the Fernet key from
    (ia_userid, timestamp, shared secret) and decrypt. Kept independent of
    borrow._seal_bearer on purpose -- if the two agree, OL and Petabox agree.
    """
    from cryptography.fernet import Fernet

    ts_str, token = ia_bearer.split("-", 1)  # first hyphen only; Fernet token contains "-"
    # HMAC-MD5 is the existing OL<->Petabox shared-secret scheme (see
    # borrow.ia_hash). usedforsecurity=False is accurate: HMAC's security does
    # not rest on MD5's collision resistance, and this derivation is not relied
    # on as a general-purpose digest.
    digest_md5 = lambda data=b"": hashlib.md5(data, usedforsecurity=False)  # noqa: E731
    seed = hmac.new(secret.encode(), ("bearer-%s-%s" % (ia_userid, ts_str)).encode(), digest_md5).hexdigest()
    key = base64.urlsafe_b64encode(hashlib.sha256(seed.encode()).digest())
    return Fernet(key).decrypt(token.encode()).decode()


def test_config_preconditions():
    """The deploy is actually configured for scoped bearer lending.

    Meaningful only inside the running OL app, where config is loaded; skipped
    when run bare (e.g. on a laptop) so a missing config reads as "not
    applicable" rather than a failure. On the cluster, where config.ia_access_secret
    is present, the flag being off is a real misconfiguration and fails here.
    """
    from infogami import config

    if not getattr(config, "ia_access_secret", None):
        pytest.skip("OL app config not loaded (no ia_access_secret); run inside the app context on the testing cluster")

    problems = []
    if not oauth2_client.config_scoped_bearer_enabled:
        problems.append("use_scoped_bearer_loans is not enabled (oauth2_client.config_scoped_bearer_enabled is False)")
    if not oauth2_client.config_oauth2_token_url:
        problems.append("ia_oauth2_token_url is not configured")
    assert not problems, "config not ready:\n  - " + "\n  - ".join(problems)


def test_seal_round_trips_with_petabox():
    """OL's _seal_bearer and the Petabox-side key derivation agree byte-for-byte.

    This is the core cross-system contract: it proves Petabox can decrypt what
    OL emits, without either side ever putting the bearer or a new secret on the
    wire. Fully local -- no VPN needed.
    """
    secret = _secret()
    userid = _env("IA_USERID") or "patron-itemname"
    bearer = "scoped-bearer-under-test"

    with patch_secret(secret):
        sealed = borrow._seal_bearer(bearer, userid, expiry_seconds=120)

    assert bearer not in sealed, "bearer token leaked into the sealed value in cleartext"
    assert _petabox_unseal(secret, userid, sealed) == bearer, "Petabox-side derivation did NOT reproduce OL's key"

    # A wrong secret must fail -- confirms the shared secret is load-bearing.
    from cryptography.fernet import InvalidToken

    with pytest.raises(InvalidToken):
        _petabox_unseal(secret + "x", userid, sealed)


def test_bookreader_link_uses_iabearer():
    """In bearer mode the BookReader link carries an encrypted iaBearer and NOT
    the legacy iaAuthToken, and that iaBearer decrypts back to the bearer token.
    """
    secret = _secret()
    userid = _env("IA_USERID") or "patron-itemname"
    bearer = "scoped-bearer-under-test"

    with patch_secret(secret):
        link = borrow.make_bookreader_auth_link("loan-key", "ocaid123", "/stream/ocaid123", ia_userid=userid, bearer_token=bearer)

    assert "iaBearer=" in link, "link is missing iaBearer"
    assert "iaAuthToken=" not in link, "legacy iaAuthToken must not appear in bearer mode"

    from urllib.parse import parse_qs, urlparse

    ia_bearer = parse_qs(urlparse(link).query)["iaBearer"][0]
    assert _petabox_unseal(secret, userid, ia_bearer) == bearer, "iaBearer did not decrypt to the bearer token"


def test_refresh_exchange_returns_token():
    """A real refresh token exchanges for a short-lived access token against the
    configured OAuth2 endpoint. Requires VPN and a refresh token you hold.
    """
    token_url = _env("IA_OAUTH2_TOKEN_URL") or oauth2_client.config_oauth2_token_url
    refresh_token = _env("IA_REFRESH_TOKEN")
    if not (token_url and refresh_token):
        pytest.skip("set IA_OAUTH2_TOKEN_URL and IA_REFRESH_TOKEN to run the live refresh exchange")

    oauth2_client.setup({"ia_oauth2_token_url": token_url, "use_scoped_bearer_loans": True})
    result = oauth2_client.refresh_access_token(refresh_token)

    assert result.access_token, "no access_token in the token-endpoint response"
    assert result.token_type.lower() == "bearer", f"unexpected token_type: {result.token_type!r}"
    assert result.expires_in > 0, "non-positive expires_in"
    # Do not print the token; report only that it arrived and how long it lives.
    print(f"PASS refresh exchange: access token received, expires_in={result.expires_in}s")


def test_issue_key_returns_refresh_token():
    """xauthn's issue_key op returns a refresh_token alongside the S3 keypair
    (jnelson's server-side change). Requires VPN and an email + issuer token
    captured from a real auth step on the testing cluster.
    """
    email = _env("IA_ISSUE_KEY_EMAIL")
    issuer_token = _env("IA_ISSUE_KEY_TOKEN")
    if not (email and issuer_token):
        pytest.skip("set IA_ISSUE_KEY_EMAIL and IA_ISSUE_KEY_TOKEN to verify xauthn returns a refresh_token")

    from openlibrary.accounts.model import InternetArchiveAccount

    response = InternetArchiveAccount.issue_key(email=email, token=issuer_token)
    assert isinstance(response, dict), f"issue_key returned {type(response).__name__}, not a dict"
    assert response.get("s3"), "issue_key did not return an s3 keypair"
    assert response.get("refresh_token"), "issue_key did NOT return a refresh_token -- jnelson's xauthn change is not deployed here"
    print("PASS issue_key: response carries both an s3 keypair and a refresh_token")


def test_bookreader_auth_accepts_bearer():
    """BookReaderAuth.php on the testing cluster accepts a freshly sealed
    iaBearer (does not 403). This is the live Petabox handshake. Requires VPN,
    the testing BookReaderAuth URL, the shared secret, and a real iaUserId.

    A real, currently-valid bearer token (IA_BEARER_TOKEN) is required: only an
    *accepted* request proves the contract. A bogus/placeholder bearer can't,
    because a failed decrypt and a decrypt-ok-but-token-rejected both surface as
    the same 4xx on an auth endpoint -- the status alone can't tell them apart.
    The seal/domain-separation contract itself is proven offline and
    deterministically by test_seal_round_trips_with_petabox and
    test_bookreader_link_uses_iabearer; this test adds only that the *deployed*
    Petabox accepts a genuinely sealed, valid token.
    """
    auth_url = _env("IA_BOOKREADER_AUTH_URL")
    userid = _env("IA_USERID")
    bearer = _env("IA_BEARER_TOKEN")
    if not (auth_url and userid and bearer):
        pytest.skip("set IA_BOOKREADER_AUTH_URL, IA_USERID and IA_BEARER_TOKEN (a real, valid token) to run the live Petabox accept check")
    secret = _secret()

    with patch_secret(secret):
        ia_bearer = borrow._seal_bearer(bearer, userid, expiry_seconds=120)

    # Don't follow the redirect into the reader; the accept/reject is the status here.
    response = requests.get(auth_url, params={"iaUserId": userid, "iaBearer": ia_bearer}, timeout=15, allow_redirects=False)
    print(f"BookReaderAuth responded HTTP {response.status_code}")
    assert response.status_code < 400, (
        f"Petabox did NOT accept a valid sealed bearer (HTTP {response.status_code}). A 4xx here means either the "
        f"seal failed to decrypt or the token was rejected; a 5xx means a parse/server error:\n{response.text[:500]}"
    )


class patch_secret:
    """Context manager: make borrow.ia_hash see ``secret`` as config.ia_access_secret.

    borrow.ia_hash reads config.ia_access_secret directly; when running outside a
    fully-loaded app (e.g. bare pytest on the cluster) set it for the duration.
    """

    def __init__(self, secret: str):
        self.secret = secret

    def __enter__(self):
        from infogami import config

        self._config = config
        self._had = hasattr(config, "ia_access_secret")
        self._old = getattr(config, "ia_access_secret", None)
        config.ia_access_secret = self.secret
        return self

    def __exit__(self, *exc):
        if self._had:
            self._config.ia_access_secret = self._old
        else:
            with contextlib.suppress(AttributeError):
                del self._config.ia_access_secret


if __name__ == "__main__":
    import sys

    os.environ.setdefault("OL_INTEGRATION_TESTING", "1")
    sys.exit(pytest.main([__file__, "-v", "-s"]))
