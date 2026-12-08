"""FastAPI endpoints for the v1 Imports *Projects* API (``/api/import/projects``).

A **Project** is an account's submission stream: a plain submit to
``POST /api/import/patches`` groups into the account's default Project's current
open Batch per the Project's ``batch_cycle`` (see
:mod:`openlibrary.core.import_projects` and ``core.import_patches.resolve_batch``).

``PUT /api/import/projects/{project_id}`` **reconfigures** a Project -- its
``name`` and ``batch_cycle_seconds``. Authorisation mirrors the Patches API's
privilege split (``?scope=all``): you may reconfigure **your own** Project;
**librarian+/admin** may reconfigure anyone's. A Project you may not touch (or
that does not exist) returns **404** -- the same probe-proof hiding
``GET /api/import/patches/{id}`` uses, so a stranger cannot discover which
Project ids exist. Errors are ``problem+json`` (RFC 9457).

This endpoint is async and calls the async model directly. It reuses the Patches
API's authentication dependency and problem+json machinery (the app-level
:class:`~openlibrary.fastapi.import_patches.ImportsProblem` handler renders every
error here too).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Path
from psycopg.errors import UniqueViolation
from pydantic import BaseModel, Field

from openlibrary.core.import_projects import ImportProject, ImportProjects
from openlibrary.fastapi.import_patches import (
    _PROBLEM_RESPONSE,
    ImportAccountDep,
    ImportsProblem,
)

logger = logging.getLogger("openlibrary.import_projects")

router = APIRouter(tags=["import"])


class ProjectReconfigure(BaseModel):
    """The ``PUT`` body: the reconfigurable Project fields (all optional).

    At least one must be present. ``name`` and ``batch_cycle_seconds`` are the
    only reconfigurable fields in v1.
    """

    name: str | None = Field(default=None, min_length=1, description="A new name for the Project (unique per owner).")
    batch_cycle_seconds: int | None = Field(
        default=None,
        gt=0,
        description="How long a Batch stays open before a new one opens, in seconds (default 86400 = 1 day).",
    )


class Project(BaseModel):
    """A Project resource.

    ``batch_cycle_seconds`` is the SAME field PUT accepts, so a client can round
    trip exactly what GET returns.
    """

    project_id: int
    owner: str
    name: str
    batch_cycle_seconds: int
    config: dict
    current_batch_id: int | None = None


class Batch(BaseModel):
    """A Batch belonging to a Project (its history), newest first on GET."""

    batch_id: int
    name: str | None = None
    submitter: str | None = None
    submit_time: datetime | None = None


class ProjectDetail(Project):
    """A Project plus its Batches -- the ``GET /api/import/projects/{id}`` body."""

    batches: list[Batch] = Field(default_factory=list)


def _to_resource(project: ImportProject) -> Project:
    return Project(
        project_id=project.id,
        owner=project.owner,
        name=project.name,
        batch_cycle_seconds=project.batch_cycle_seconds,
        config=project.config,
        current_batch_id=project.current_batch_id,
    )


def _authorize(project: ImportProject | None, account, project_id: int) -> ImportProject:
    """Return ``project`` if the account may touch it, else raise a hiding 404.

    A missing Project and one the caller may not touch return the SAME 404, so a
    non-owner cannot probe which Project ids exist (as ``GET`` Patch does). You
    may touch your own Project; librarian+/admin may touch anyone's.
    """
    if project is None or (project.owner != account.username and not account.is_privileged):
        raise ImportsProblem(404, "not-found", f"No Project {project_id}.")
    return project


@router.get(
    "/api/import/projects/{project_id}",
    summary="Fetch a Project and its Batches",
    response_model=ProjectDetail,
    responses={401: _PROBLEM_RESPONSE, 404: _PROBLEM_RESPONSE},
)
async def get_project(
    project_id: Annotated[int, Path(description="The Project's id.")],
    account: ImportAccountDep,
) -> ProjectDetail:
    """Fetch a Project -- its config and its Batches (history, newest first).

    You may fetch your own Project; librarians may fetch any. A Project you may
    not see returns 404 (hidden, not 403, so ids cannot be probed).
    """
    project = _authorize(await ImportProjects.get(project_id), account, project_id)
    batch_rows = await ImportProjects.select_batches_by_project(project.id)
    batches = [Batch(batch_id=row["id"], name=row.get("name"), submitter=row.get("submitter"), submit_time=row.get("submit_time")) for row in batch_rows]
    base = _to_resource(project)
    return ProjectDetail(**base.model_dump(), batches=batches)


@router.put(
    "/api/import/projects/{project_id}",
    summary="Reconfigure a Project",
    response_model=Project,
    responses={
        400: _PROBLEM_RESPONSE,
        401: _PROBLEM_RESPONSE,
        404: _PROBLEM_RESPONSE,
        409: {**_PROBLEM_RESPONSE, "description": "A Project the owner already uses has that name."},
    },
)
async def reconfigure_project(
    project_id: Annotated[int, Path(description="The Project's id.")],
    body: ProjectReconfigure,
    account: ImportAccountDep,
) -> Project:
    """Reconfigure your Project's ``name`` and/or ``batch_cycle_seconds``.

    You may reconfigure your own Project; librarians may reconfigure any. A
    Project you may not touch returns 404 (it is hidden, not 403, so ids cannot
    be probed).
    """
    _authorize(await ImportProjects.get(project_id), account, project_id)

    if body.name is None and body.batch_cycle_seconds is None:
        raise ImportsProblem(400, "bad-request", "Provide at least one of name or batch_cycle_seconds to reconfigure.")

    try:
        updated = await ImportProjects.update_config(
            project_id,
            name=body.name,
            batch_cycle_seconds=body.batch_cycle_seconds,
        )
    except UniqueViolation:
        raise ImportsProblem(409, "conflict", f"You already have a Project named {body.name!r}.")

    # update_config returns None only if the row vanished between the check above
    # and the UPDATE (a concurrent delete) -- treat it as not-found.
    if updated is None:
        raise ImportsProblem(404, "not-found", f"No Project {project_id}.")
    return _to_resource(updated)
