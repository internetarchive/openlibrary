"""Shared problem+json error vocabulary for the Imports v1 APIs (RFC 9457).

Patches, Projects and Batches all raise :class:`ImportsProblem` and share one
app-level :func:`imports_problem_handler`, so every imports error has one shape.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi.responses import JSONResponse
from pydantic import BaseModel

if TYPE_CHECKING:
    from fastapi import Request

#: Problem ``type`` URIs dereference here (the error-vocabulary docs).
ERROR_BASE = "https://openlibrary.org/dev/imports/errors"

PROBLEM_MEDIA_TYPE = "application/problem+json"

#: Human-readable titles for the shared imports error vocabulary.
_ERROR_TITLES = {
    "missing-required-field": "Missing required field",
    "invalid-value": "Invalid value",
    "invalid-uuid": "Invalid idempotency key",
    "type-error": "Malformed record",
    "edit-invalid": "Invalid edit",
    "delete-invalid": "Invalid delete",
    "create-raw-invalid": "Invalid create-raw",
    "create-relational-invalid": "Invalid create-relational",
    "conflict": "Conflict",
    "bad-request": "Bad request",
    "not-authenticated": "Authentication required",
    "forbidden": "Insufficient permissions",
    "not-found": "Not found",
    "not-implemented": "Not implemented yet",
    "service-unavailable": "Service temporarily unavailable",
    "unhandled-exception": "Unexpected server error",
}


class ImportsProblem(Exception):
    """An imports error carried to the client as ``application/problem+json``."""

    def __init__(self, status: int, code: str, detail: str, uuid: str | None = None):
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail
        self.uuid = uuid

    def body(self) -> dict[str, Any]:
        problem: dict[str, Any] = {
            "type": f"{ERROR_BASE}/{self.code}",
            "title": _ERROR_TITLES.get(self.code, self.code),
            "status": self.status,
            "detail": self.detail,
        }
        if self.uuid is not None:
            problem["uuid"] = self.uuid
        return problem


def not_found(resource: str, ident: object) -> ImportsProblem:
    """A 404 for a missing imports resource (a Patch, Batch or Project)."""
    return ImportsProblem(404, "not-found", f"No {resource} {ident!r}.")


def scope_all_forbidden() -> ImportsProblem:
    """The 403 for ``?scope=all`` from a non-privileged account."""
    return ImportsProblem(403, "forbidden", "`?scope=all` requires a librarian or higher account.")


async def imports_problem_handler(_request: Request, exc: Exception) -> JSONResponse:
    """Render an :class:`ImportsProblem` as ``application/problem+json``."""
    assert isinstance(exc, ImportsProblem)
    return JSONResponse(status_code=exc.status, content=exc.body(), media_type=PROBLEM_MEDIA_TYPE)


class Problem(BaseModel):
    """RFC 9457 problem+json error body."""

    type: str
    title: str
    status: int
    detail: str
    uuid: str | None = None


_PROBLEM_RESPONSE = {
    "model": Problem,
    "content": {PROBLEM_MEDIA_TYPE: {}},
    "description": "problem+json error (RFC 9457).",
}
