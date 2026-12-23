"""FastAPI endpoint for merging authors.

Migrated from openlibrary.plugins.upstream.merge_authors.merge_authors_json.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, model_validator

from infogami.infobase.client import ClientException
from openlibrary.fastapi.auth import SuperLibrarianOrHigherDep  # noqa: TC001
from openlibrary.fastapi.shared.dependencies import ClientIpDep  # noqa: TC001
from openlibrary.plugins.upstream.edits import perform_merge_update
from openlibrary.plugins.upstream.merge_authors import (
    AuthorMergeEngine,
    AuthorRedirectEngine,
)
from openlibrary.utils.request_context import web_ctx_ip

router = APIRouter(tags=["merge-authors"])


AuthorKey = Annotated[str, Field(pattern=r"^/authors/OL\d+A$")]


class MergeAuthorsBody(BaseModel):
    master: AuthorKey
    # Each duplicate is saved as a redirect, so a bad key (e.g. "/authors/") would create a junk redirect doc.
    duplicates: Annotated[list[AuthorKey], Field(min_length=1)]
    mrid: int | None = None
    comment: str | None = None
    olids: str = ""

    @model_validator(mode="after")
    def master_not_in_duplicates(self) -> MergeAuthorsBody:
        if self.master in self.duplicates:
            raise ValueError("master must not be one of the duplicates")
        return self


def _merge(master: str, duplicates: list[str], client_ip: str) -> Any:
    with web_ctx_ip(client_ip):
        return AuthorMergeEngine(AuthorRedirectEngine()).merge(master, duplicates)


@router.post("/authors/merge.json")
async def merge_authors_json(user: SuperLibrarianOrHigherDep, client_ip: ClientIpDep, data: MergeAuthorsBody) -> Any:
    # Author merge *execution* is restricted to super-librarians/admins
    # (``SuperLibrarianOrHigherDep``), mirroring the edition merge path. Plain
    # librarians may only request merges for review, not execute them.
    # GHSA-76ph-mjgc-3wrf / CWE-862 (missing authorization).
    try:
        # The Infobase merge is sync I/O, so keep it off the event loop.
        merge_result = await run_in_threadpool(_merge, data.master, data.duplicates, client_ip)
    except ClientException as e:
        raise HTTPException(
            status_code=400,
            detail=e.get_data() or str(e),
        )

    await perform_merge_update(username=user.username, mrid=data.mrid, olids=data.olids, comment=data.comment)

    return merge_result
