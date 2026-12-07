"""Demonstration endpoints for the OAuth2 bearer-token auth seam (PoC).

These two endpoints exist only to *prove* the DRY seam end-to-end — a read and a
write — without entangling production endpoints in prototype code:

* ``GET  /api/oauth2/whoami`` — read: echoes the authenticated patron, the auth
  method, and (for bearer tokens) the issuer + scope-derived capabilities. Works
  under a session cookie, an OAuth2 bearer token, or anonymously.
* ``POST /api/oauth2/echo`` — write: requires a bearer token carrying the
  ``write`` capability (scope ``openlibrary:write`` or broader), demonstrating
  least-privilege scope enforcement that a cookie cannot express.

Because the seam logs the bearer patron into the request's site connection,
``get_current_user()`` resolves transparently here — the same call every
existing cookie-authenticated endpoint already makes.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends

from openlibrary.accounts import get_current_user
from openlibrary.core.bearer_auth import BearerIdentity
from openlibrary.fastapi.auth import get_bearer_identity, require_capability

router = APIRouter(prefix="/api/oauth2", tags=["oauth2-poc"])

BearerIdentityDep = Annotated[BearerIdentity | None, Depends(get_bearer_identity)]


@router.get("/whoami")
async def whoami(bearer: BearerIdentityDep) -> dict[str, Any]:
    """Report who the caller is and how they authenticated."""
    user = get_current_user()
    if user is None:
        return {"authenticated": False, "auth_method": "anonymous"}

    result: dict[str, Any] = {
        "authenticated": True,
        "user_key": user.key,
        "auth_method": "bearer" if bearer else "cookie",
    }
    if bearer:
        result["oauth2"] = {
            "issuer": bearer.claims.issuer,
            "subject": bearer.claims.subject,
            "scopes": list(bearer.claims.scopes),
            "capabilities": sorted(bearer.capabilities),
        }
    return result


@router.post("/echo")
async def echo(
    bearer: Annotated[Any, Depends(require_capability("write"))],
    message: Annotated[str, Body(embed=True)] = "",
) -> dict[str, Any]:
    """A stand-in write: succeeds only for a bearer token with ``write``."""
    return {
        "ok": True,
        "echo": message,
        "written_by": bearer.user_key,
        "capabilities": sorted(bearer.capabilities),
    }
