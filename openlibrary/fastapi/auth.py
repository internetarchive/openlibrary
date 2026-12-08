"""
FastAPI authentication dependencies for reading Open Library session cookies.

This module provides dependencies for authenticating users based on the existing
Open Library session cookie format.
"""

from __future__ import annotations

import logging
from typing import Annotated
from urllib.parse import unquote

from fastapi import Depends, HTTPException, status
from fastapi.security import APIKeyCookie
from pydantic import BaseModel, Field

from infogami import config
from openlibrary.accounts import get_current_user
from openlibrary.accounts.model import get_secret_key, verify_hash
from openlibrary.core.bearer_auth import BearerIdentity  # noqa: TC001

logger = logging.getLogger(__name__)


class AuthenticatedUser(BaseModel):
    """Model representing an authenticated user."""

    username: str = Field(..., description="The username (without /people/ prefix)")
    user_key: str = Field(..., description="The full user key (e.g., /people/username)")
    timestamp: str = Field(..., description="The timestamp from the cookie")

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "username": "openlibrary",
                    "user_key": "/people/openlibrary",
                    "timestamp": "2026-01-18T17:25:46",
                }
            ]
        }
    }


# Define the session cookie as a FastAPI security scheme so it appears
# in the auto-generated OpenAPI/Swagger documentation.
session_cookie = APIKeyCookie(
    name=config.get("login_cookie_name", "session"),
    auto_error=False,
)


def authenticate_user_from_cookie(cookie_value: str | None) -> AuthenticatedUser | None:
    """Authenticate a user from a session cookie.

    Args:
        cookie_value: The raw cookie value (URL-encoded), or None

    Returns:
        AuthenticatedUser if cookie is valid, None otherwise
    """
    if not cookie_value:
        return None

    try:
        decoded = unquote(cookie_value)

        # Split into parts: /people/username,timestamp,salt$hash
        parts = decoded.split(",")

        if len(parts) != 3:
            return None

        user_key, timestamp, hash_value = parts

        # Verify the hash
        text_to_hash = f"{user_key},{timestamp}"
        secret_key = get_secret_key()

        if not verify_hash(secret_key, text_to_hash, hash_value):
            return None

        # Extract username from user_key
        if not user_key.startswith("/people/"):
            return None

        username = user_key[len("/people/") :]

        return AuthenticatedUser(
            username=username,
            user_key=user_key,
            timestamp=timestamp,
        )

    except ValueError as e:
        logger.error(f"Error decoding cookie: {e}")
        return None


async def get_authenticated_user(
    session: Annotated[str | None, Depends(session_cookie)],
) -> AuthenticatedUser | None:
    """FastAPI dependency to get the authenticated user from the session cookie.

    This function can be used as a dependency in FastAPI routes:

    @app.get("/protected")
    async def protected_route(
        user: Annotated[AuthenticatedUser | None, Depends(get_authenticated_user)],
    ):
        if user:
            return {"message": f"Hello {user.username}!"}
        else:
            raise HTTPException(status_code=401, detail="Not authenticated")
    """
    return authenticate_user_from_cookie(session)


async def require_authenticated_user(
    user: Annotated[AuthenticatedUser | None, Depends(get_authenticated_user)],
) -> AuthenticatedUser:
    """FastAPI dependency that requires authentication.

    Use this when you want to ensure a user is authenticated, returning 401 if not.

    @app.get("/protected")
    async def protected_route(
        user: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
    ):
        return {"message": f"Hello {user.username}!"}
    """
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Session"},
        )

    return user


def _is_librarian_from_authenticated_user(user: AuthenticatedUser | None) -> bool:
    """Return True if the authenticated user is a librarian.

    AuthenticatedUser has no groups, so load the full User via site.
    Return False for anon or on error.
    """
    if not user:
        return False
    from openlibrary.utils.request_context import site  # noqa: PLC0415

    try:
        user_obj = site.get().get(f"/people/{user.username}")
    except Exception:  # noqa: BLE001
        return False
    return bool(user_obj and user_obj.is_librarian_or_higher())


def is_librarian(
    user: Annotated[AuthenticatedUser | None, Depends(get_authenticated_user)] = None,
) -> bool:
    """Check if user is librarian, without requiring login.

    Returns True for librarian/admin/super-librarian, False otherwise.
    Use for flags like show_merge_authors.
    """
    return _is_librarian_from_authenticated_user(user)


async def require_librarian(
    _: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
) -> AuthenticatedUser:
    """FastAPI dependency that requires librarian-level access.

    Checks that the authenticated user has admin, librarian, or super-librarian role.
    Returns 403 if the user lacks sufficient permissions.

    Usage:
        @router.get("/protected")
        async def protected_route(
            _: Annotated[AuthenticatedUser, Depends(require_librarian)],
        ):
            return {"message": "You have librarian access!"}
    """
    user = get_current_user()
    if not (user and user.is_librarian_or_higher()):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions",
        )

    return _


LibrarianDep = Annotated[AuthenticatedUser, Depends(require_librarian)]


def require_super_librarian_or_higher(
    _: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
) -> AuthenticatedUser:
    """FastAPI dependency that requires super-librarian-level access.

    A plain ``def``, so FastAPI runs it in the threadpool: ``get_current_user``
    blocks on infobase.

    Checks that the authenticated user is an admin or super-librarian
    (``is_super_librarian_or_higher``). Returns 403 if the user lacks
    sufficient permissions. Narrower than ``require_librarian``, which also
    admits ordinary librarians.

    Usage:
        @router.delete("/protected")
        async def protected_route(
            _: Annotated[AuthenticatedUser, Depends(require_super_librarian_or_higher)],
        ):
            return {"message": "You have super-librarian access!"}
    """
    user = get_current_user()
    if not (user and user.is_super_librarian_or_higher()):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions",
        )

    return _


SuperLibrarianOrHigherDep = Annotated[AuthenticatedUser, Depends(require_super_librarian_or_higher)]


async def require_maintainer(
    _: Annotated[AuthenticatedUser, Depends(require_authenticated_user)],
) -> AuthenticatedUser:
    """FastAPI dependency that requires maintainer-level access.

    Checks that the authenticated user is a member of the maintainers or admin
    usergroup. Returns 403 if the user lacks sufficient permissions.

    Usage:
        @router.get("/protected")
        async def protected_route(
            _: Annotated[AuthenticatedUser, Depends(require_maintainer)],
        ):
            return {"message": "You have maintainer access!"}
    """
    user = get_current_user()
    if not (user and user.is_maintainer()):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions",
        )

    return _


MaintainerDep = Annotated[AuthenticatedUser, Depends(require_maintainer)]


# --------------------------------------------------------------------------- #
# OAuth2 bearer-token dependencies (PoC — see openlibrary/core/bearer_auth.py).
#
# The bearer token is validated and the patron logged into the request's site
# connection by the request-context seam BEFORE any route runs, so cookie-based
# endpoints work unchanged under a bearer token. These dependencies are only for
# endpoints that want to (a) know the request was bearer-authenticated or
# (b) enforce a token *scope* (least-privilege), which a cookie cannot express.
# --------------------------------------------------------------------------- #


def get_bearer_identity():
    """FastAPI dependency: the resolved OAuth2 ``BearerIdentity`` for this
    request, or None if the caller did not present a valid bearer token."""
    from openlibrary.utils.request_context import bearer_identity  # noqa: PLC0415

    return bearer_identity.get()


def require_capability(capability: str):
    """Build a dependency that requires the bearer token to carry ``capability``
    (derived from its scopes). 401 without a bearer token, 403 if the token
    lacks the capability.

    Usage::

        @router.post("/thing")
        async def create_thing(_=Depends(require_capability("write"))):
            ...
    """

    async def _dep(identity: Annotated[BearerIdentity | None, Depends(get_bearer_identity)]):
        if identity is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="OAuth2 bearer token required",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if not identity.has_capability(capability):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Token lacks required capability: {capability}",
            )
        return identity

    return _dep
