# OAuth2 bearer tokens as a DRY auth credential (PoC)

> Proof of concept for [#14962](https://github.com/internetarchive/openlibrary/issues/14962).
> **Not production.** This note records the design, the trade-offs, and what
> productionizing requires.

## Goal

Let any Open Library API accept an `Authorization: Bearer <token>` credential —
**in addition to** today's S3 keys and session cookie — through **one DRY seam**,
so every API benefits without per-endpoint wiring. A patron, or a third-party app
acting for a patron, calls an OL API with a bearer token and is authenticated and
authorized as that patron.

## The seam (why it's DRY)

Open Library already funnels every request through one place that establishes the
request's identity: `set_context_from_fastapi()` (FastAPI) and
`set_context_from_legacy_web_py()` (web.py) in
`openlibrary/utils/request_context.py`. Both already do the same thing for the
session cookie — set an **infobase auth token** on the request's site
connection, after which `get_current_user()` / `site.get()` resolve the patron
everywhere.

The bearer path reuses that exact mechanism:

```
Authorization: Bearer <token>
        │
        ▼
_resolve_bearer()  ──►  authenticate_bearer_token()      (openlibrary/core/bearer_auth.py)
        │                     │
        │                     ├─ validate_token()   → issuer-pluggable (JWT/JWKS or introspection)
        │                     └─ resolve_patron()   → OL username
        ▼
_login_connection_as(conn, username)
        │   mints generate_login_code_for_user(username)  ← the SAME signed
        │   session token the cookie path carries
        ▼
every downstream get_current_user() / site.get() sees the patron
```

Because the seam mints the ordinary OL session token for the resolved patron,
**no existing endpoint changes.** A cookie-only endpoint "just works" under a
bearer token. The only endpoints that touch bearer code are those that want to
enforce a token **scope** (least privilege), which a cookie cannot express.

Precedence: if both a cookie and a bearer token are present, the **cookie wins**
(an explicit browser session). S3 keys (`Authorization: LOW access:secret` /
`X-S3-*`) are a different scheme and flow through their existing path untouched —
`_resolve_bearer()` ignores any non-`Bearer` scheme.

## Issuer-pluggable validation

`openlibrary/core/bearer_auth.py` reads `config.oauth2_resource_server.issuers`
(see `conf/oauth2_resource_server.example.yml`). Each issuer declares a `method`:

| method | how | when |
|---|---|---|
| `jwt_jwks` | verify RS256/ES256 signature against the issuer's JWKS, check `iss`/`aud`/`exp` | IA or OL-native issuer that publishes verifiable JWTs |
| `introspection` | RFC 7662 — POST the token to the issuer's introspection endpoint | opaque (non-JWT) tokens |
| `jwt_hs256` | symmetric HS256, verified natively on the stdlib | **local dev only** |

JWT-shaped tokens select their issuer from the (unverified-then-verified) `iss`
claim; opaque tokens are offered to each introspection issuer until one reports
`active`. `jwt_hs256` and introspection need **zero new dependencies** (stdlib +
`requests`). `jwt_jwks` uses **PyJWT if installed** and otherwise **fails closed**
with a log line — productionizing adds `PyJWT[crypto]`.

Validated tokens are cached in memcache for ≤60s (keyed by `sha256(token)`, so
the token never lands in cache) to avoid re-hitting JWKS/introspection in a burst.

## The two issuer models

1. **OL as resource server, Archive.org as issuer** (Mek's key complication, and
   the #12500 direction). IA mints the token; OL only *validates* it (JWKS or
   introspection) and maps the token subject — an IA screenname/itemname — to the
   linked OL account via `internetarchive_itemname` (`OpenLibraryAccount.get_by_link`).
   - *Pro:* no new authorization server in OL; one IA identity; matches the
     existing OL↔IA account link.
   - *Con:* OL depends on IA's JWKS/introspection availability and token format;
     revocation is IA's to drive; `aud` must pin OL so an IA token minted for a
     different audience can't be replayed at OL.

2. **OL as its own issuer** (the #11814 authorization-server path). OL mints and
   validates its own tokens; subject is the OL username directly.
   - *Pro:* OL owns scopes, consent, revocation, and token lifetime.
   - *Con:* OL must run/maintain an authorization server, key rotation, and a
     consent UI — all **out of scope** for this PoC.

The seam accommodates **both at once**: multiple issuers can be configured, and a
request is authenticated by whichever issuer validates its token.

## Scope → capability (stub)

`SCOPE_CAPABILITIES` maps token scopes to a coarse capability set
(`read` / `write` / `import`). Endpoints opt into enforcement with
`require_capability("write")` (`openlibrary/fastapi/auth.py`). This is a
placeholder for a real scope taxonomy negotiated with IA and the #11814 consent
flow.

## Demonstration endpoints

`openlibrary/fastapi/oauth2_demo.py`:

- `GET /api/oauth2/whoami` — read; reports the patron and auth method (cookie vs
  bearer), plus issuer/scopes/capabilities for bearer.
- `POST /api/oauth2/echo` — write; requires a bearer token with the `write`
  capability (401 without a token, 403 without the scope).

(The issue suggests `/api/import/patches` as the write demo; that endpoint lives
on the `imports-v1` branch. This PoC targets `master`, so it ships a
self-contained demo write instead of coupling to an unmerged branch. The seam is
endpoint-agnostic — once `/api/import/patches` lands, it accepts bearer tokens
with no change, and can add `require_capability("import")` if desired.)

## Security considerations

- **⚠️ Scope posture is default-ALLOW on existing endpoints (the headline
  tradeoff).** Because the seam logs a bearer-authed request in *exactly like a
  cookie*, a valid bearer token grants **full patron access on every endpoint
  that does not opt into `require_capability`**. Scope enforcement is
  **default-deny only where a capability check is added**, and **default-allow
  everywhere else.** For this PoC that is acceptable (it proves the seam and
  keeps the blast radius to whatever the patron could already do with a cookie).
  **Productionizing MUST flip this**: define the default posture — ideally
  **default-deny for bearer tokens**, with endpoints explicitly opting into the
  scopes they permit — alongside a real scope taxonomy. Until then, a token's
  scope is advisory except at the few endpoints that check it.
- **Audience (`aud`).** When an issuer config names an `audience`, the token MUST
  carry it or validation fails closed. This is what stops an IA token minted for
  some other IA service from being replayed at OL.
- **Patron resolution.** A validated token with no linked/active OL account
  resolves to anonymous (fail closed), never to a partial identity.
- **Revocation.** Local JWT verification can't see a revoked-but-unexpired token;
  the ≤60s cache widens that window slightly. Short token lifetimes + the
  introspection method (which asks the issuer every time) are the mitigations.
  Productionizing needs a revocation story agreed with IA.
- **Fail closed everywhere.** Unknown issuer, bad signature, expired, wrong
  audience, unresolvable patron, PyJWT missing, cache error — all yield an
  anonymous request, never an authenticated one.
- **No token logging.** Tokens are never logged; cache keys are hashed.
- **Transport.** Bearer tokens are only acceptable over HTTPS (enforced at the
  edge, as with cookies).

## What productionizing requires

0. **Decide the default scope posture — the key tradeoff.** The PoC is
   default-allow (a bearer token works on every endpoint that doesn't check a
   capability, exactly like a cookie). Production should move to **default-deny
   for bearer**: a token is accepted only for the scopes it was granted, and
   endpoints opt into the scopes they permit. This is the single biggest
   difference between the PoC and a shippable design.
1. Agree the IA token format with Archive.org: JWKS URL + claims (`sub`, `aud`,
   `scope`, `exp`), or an introspection endpoint + client credentials (stored in
   `olsystem`, not in-repo).
2. Add `PyJWT[crypto]` to `requirements.txt` for RS256/ES256 + JWKS.
3. A real scope taxonomy and scope→capability mapping, aligned with #11814's
   consent screen.
4. A revocation story (short lifetimes and/or introspection; maybe a revocation
   list).
5. Rate limiting and metrics on the validation path (JWKS/introspection calls).
6. Decide S3-key deprecation posture — bearer can eventually replace S3 keys for
   third-party API access.

## Files

| File | Purpose |
|---|---|
| `openlibrary/core/bearer_auth.py` | Issuer-pluggable validation, patron resolution, scope→capability |
| `openlibrary/utils/request_context.py` | The DRY seam (both FastAPI + web.py) |
| `openlibrary/fastapi/auth.py` | `get_bearer_identity`, `require_capability` dependencies |
| `openlibrary/fastapi/oauth2_demo.py` | Demonstration read + write endpoints |
| `conf/oauth2_resource_server.example.yml` | Example issuer configuration |
| `openlibrary/tests/core/test_bearer_auth.py` | Unit tests |
| `openlibrary/tests/fastapi/test_oauth2_demo.py` | Endpoint/seam tests |
