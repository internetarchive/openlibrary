"""FastAPI endpoint for merging editions (#14774).

Mirrors ``openlibrary/fastapi/merge_authors.py``: the mutating edition merge
runs here (new endpoints go in FastAPI, not web.py), reusing the shared
``EditionMergeEngine``. The ``/books/merge`` GET page stays in web.py and drives
this endpoint from its form.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from infogami.infobase.client import ClientException
from openlibrary.accounts import get_current_user
from openlibrary.fastapi.auth import LibrarianDep  # noqa: TC001
from openlibrary.fastapi.shared.dependencies import ClientIpDep  # noqa: TC001
from openlibrary.plugins.upstream.merge_editions import (
    get_edition_merge_engine,
    record_edition_merge,
    resolve_edition_merge,
)
from openlibrary.utils.request_context import web_ctx_ip

router = APIRouter(tags=["merge-editions"])


class MergeEditionsBody(BaseModel):
    master: str
    duplicates: list[str]
    mrid: int | None = None
    comment: str | None = None
    olids: str = ""


def _merge(master: str, duplicates: list[str], client_ip: str) -> tuple[Any, str, list[str]]:
    with web_ctx_ip(client_ip):
        # Executing a merge (vs. requesting one) is a super-librarian action; librarians
        # may only submit a pending request via the web.py /books/merge form. The lookup
        # is a blocking site read, so it runs here in the threadpool, not on the event loop.
        current = get_current_user()
        if not (current and current.is_super_librarian_or_higher()):
            raise PermissionError("Edition merges require super-librarian access")
        # Validate inside the request context (needs site), then merge.
        master_key, duplicate_keys = resolve_edition_merge(master, duplicates)
        result = get_edition_merge_engine().merge(master_key, duplicate_keys)
        return result, master_key, duplicate_keys


@router.post("/books/merge.json")
async def merge_editions_json(user: LibrarianDep, client_ip: ClientIpDep, data: MergeEditionsBody) -> Any:
    try:
        # The Infobase merge (and the blocking super-librarian check) is sync I/O,
        # so keep it off the event loop.
        merge_result, master_key, duplicate_keys = await run_in_threadpool(_merge, data.master, data.duplicates, client_ip)
    except PermissionError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except ClientException as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=e.get_data() or str(e))

    # Record the queue row from the *resolved* keys so it reflects exactly what was
    # merged, not whatever the request body claimed.
    olids = [key.split("/")[-1] for key in [master_key, *duplicate_keys]]
    await run_in_threadpool(record_edition_merge, user.username, data.mrid, olids, data.comment)

    return merge_result
