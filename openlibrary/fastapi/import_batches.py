"""FastAPI endpoints for the v1 Imports *Batches* API.

A **Batch** is an explicit, named group of Patches with a stable ``batch_id`` to
submit against and poll. ``POST /api/import/batches`` creates one (optionally
named, in a named Project or your account's default); ``GET /api/import/batches``
lists yours (``?scope=all`` widens it for privileged accounts);
``GET /api/import/batches/{batch_id}`` fetches one with its Project and per-status
item counts. Auth, errors (``problem+json``, RFC 9457) and the privileged
``?scope=all`` gate are identical to the Patches API -- this reuses that
machinery rather than redefining it.

Service/routing logic is in :mod:`openlibrary.core.import_batches`; the Patches
API this sits beside is :mod:`openlibrary.fastapi.import_patches`.

Contract: the Imports developer portal (``/developers/imports``) and epic #13775.
"""

from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from openlibrary.core import import_batches

# Reuse the Patches API's auth, error vocabulary and problem+json shape so the two
# endpoints present one consistent contract (the ImportsProblem handler registered
# in asgi_app covers errors raised here too).
from openlibrary.fastapi.import_patches import (
    _PROBLEM_RESPONSE,
    ImportAccountDep,
    ImportsProblem,
)

router = APIRouter(tags=["import"])


# --- OpenAPI schemas --------------------------------------------------------


class BatchResource(BaseModel):
    """A Batch as created, fetched or listed."""

    batch_id: int = Field(description="The id to poll at /api/import/batches/{batch_id}.")
    name: str | None = Field(default=None, description="The Batch's free-text label (not unique).")
    project_id: int | None = Field(default=None, description="The Project this Batch belongs to (the stable reference).")
    project: str | None = Field(default=None, description="The Project's current name (a human label; mutable).")
    submitter: str | None = Field(default=None, description="The account that created the Batch.")
    status: str = Field(
        description=(
            "A batch-level rollup of the items. `needs_review`, `processing` and `failed` are"
            " item statuses (from IMPORT_ITEM_STATUSES); `empty` (no items) and `complete`"
            " (all items a terminal success) are derived batch-level tokens, not item statuses."
            " `counts` is the authoritative per-status breakdown."
        )
    )
    counts: dict[str, int] = Field(default_factory=dict, description="Item count per status (the source of truth for `status`).")
    added_time: str | None = Field(default=None, description="When the Batch was created (ISO 8601).")


class BatchList(BaseModel):
    """A page of Batches."""

    total: int
    scope: str = Field(description="`mine` or `all`.")
    batches: list[BatchResource]


class BatchCreate(BaseModel):
    """The (optional) body for creating a Batch."""

    name: str | None = Field(default=None, description="A label for the Batch. Generated if omitted.")
    project_id: int | None = Field(default=None, description="The id of the Project to create it in. Your default Project if omitted.")


# --- helpers ----------------------------------------------------------------


async def _parse_create_body(request: Request) -> BatchCreate:
    """Parse the optional JSON create body: an empty body means all defaults."""
    body = (await request.body()).strip()
    if not body:
        return BatchCreate()
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError as e:
        raise ImportsProblem(400, "bad-request", f"Body is not valid JSON: {e}.")
    if not isinstance(parsed, dict):
        raise ImportsProblem(400, "bad-request", "A create body must be a JSON object with optional `name` and `project_id`.")
    if parsed.get("name") is not None and not isinstance(parsed["name"], str):
        raise ImportsProblem(422, "invalid-value", "`name` must be a string.")
    # A JSON bool is an int in Python; reject it so True can't pass as project 1.
    if parsed.get("project_id") is not None and (not isinstance(parsed["project_id"], int) or isinstance(parsed["project_id"], bool)):
        raise ImportsProblem(422, "invalid-value", "`project_id` must be an integer.")
    return BatchCreate(name=parsed.get("name"), project_id=parsed.get("project_id"))


# --- endpoints --------------------------------------------------------------


@router.post(
    "/api/import/batches",
    status_code=201,
    summary="Create a Batch",
    response_model=BatchResource,
    responses={
        201: {"description": "Batch created. The receipt + a Location header."},
        400: _PROBLEM_RESPONSE,
        401: _PROBLEM_RESPONSE,
        404: {**_PROBLEM_RESPONSE, "description": "The given `project_id` does not exist for this account."},
        422: _PROBLEM_RESPONSE,
    },
)
async def create_batch(request: Request, account: ImportAccountDep) -> JSONResponse:
    """Create a Batch in a Project (the `project_id` you give, or your account's default).

    Gives you a stable `batch_id` to submit Patches against and to poll. The body
    is optional: `{"name": "...", "project_id": 42}`, both optional.
    """
    create = await _parse_create_body(request)
    try:
        receipt = await import_batches.create_batch(account.username, name=create.name, project_id=create.project_id)
    except import_batches.BatchError as e:
        status = 404 if e.code == "not-found" else 400
        raise ImportsProblem(status, e.code, e.detail)
    return JSONResponse(
        status_code=201,
        content=receipt,
        headers={"Location": f"/api/import/batches/{receipt['batch_id']}"},
    )


@router.get(
    "/api/import/batches/{batch_id}",
    summary="Fetch one Batch",
    response_model=BatchResource,
    responses={401: _PROBLEM_RESPONSE, 404: _PROBLEM_RESPONSE},
)
async def get_batch(batch_id: str, account: ImportAccountDep) -> BatchResource:
    """Fetch one Batch -- its Project, status rollup and per-status item counts."""
    try:
        bid = int(batch_id)
    except ValueError:
        raise ImportsProblem(404, "not-found", f"No Batch {batch_id!r}.")
    batch = await import_batches.get_batch(bid)
    # Don't leak another account's Batch to a non-privileged caller -- 404, not
    # 403, so a stranger cannot even probe which ids exist.
    if batch is None or (batch.get("submitter") != account.username and not account.is_privileged):
        raise ImportsProblem(404, "not-found", f"No Batch {batch_id!r}.")
    return BatchResource(**batch)


@router.get(
    "/api/import/batches",
    summary="List your Batches",
    response_model=BatchList,
    responses={401: _PROBLEM_RESPONSE, 403: _PROBLEM_RESPONSE},
)
async def list_batches(
    account: ImportAccountDep,
    status: Annotated[str | None, Query(description="Keep only Batches holding an item of this status, e.g. `needs_review`.")] = None,
    project_id: Annotated[int | None, Query(description="Keep only Batches in this Project.")] = None,
    scope: Annotated[str, Query(description="`mine` (default) or `all` (privileged -- everyone's Batches).")] = "mine",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> BatchList:
    """List your Batches, newest first; filter by `status` or `project_id`; `?scope=all` widens it for privileged accounts."""
    scope_all = scope == "all"
    if scope_all and not account.is_privileged:
        raise ImportsProblem(403, "forbidden", "`?scope=all` requires a librarian or higher account.")
    total, batches = await import_batches.list_batches(account.username, status=status, project_id=project_id, scope_all=scope_all, limit=limit, offset=offset)
    return BatchList(total=total, scope="all" if scope_all else "mine", batches=[BatchResource(**b) for b in batches])
