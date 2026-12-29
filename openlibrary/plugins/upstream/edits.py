"""Helpers for community edit (merge) requests."""

from typing import Literal

from openlibrary.core.edits import CommunityEditsQueue
from openlibrary.utils.request_context import site


async def perform_merge_update(username: str, mrid: int | None, olids: str, comment: str | None) -> None:
    """Close the given merge request, or record a new already-merged author merge request."""
    if mrid:
        await CommunityEditsQueue.update_request_status(mrid, CommunityEditsQueue.STATUS["MERGED"], username, comment)
        return

    olid_list = olids.split(",")
    title = create_title(CommunityEditsQueue.TYPE["AUTHOR_MERGE"], olid_list)
    url = create_url(CommunityEditsQueue.TYPE["AUTHOR_MERGE"], olid_list)
    await CommunityEditsQueue.submit_request(
        url,
        username,
        reviewer=username,
        status=CommunityEditsQueue.STATUS["MERGED"],
        title=title,
        comment=comment,
        mr_type=CommunityEditsQueue.TYPE["AUTHOR_MERGE"],
        unique_url=True,
    )


class MergeRequestConflict(Exception):
    """The queue refused the change, e.g. the request already exists or is closed; the message says why."""


def create_request(
    username: str,
    action: Literal["create-pending", "create-merged"],
    mr_type: int,
    olids: str,
    comment: str | None = None,
    primary: str | None = None,
) -> int:
    """Open a merge request, or record one already merged by ``username``; returns its id."""
    olid_list = olids.split(",")
    url = create_url(mr_type, olid_list, primary=primary)
    if mr_type in CommunityEditsQueue.TYPE.values() and CommunityEditsQueue.exists_sync(url):
        raise MergeRequestConflict("A merge request for these items already exists.")

    merged = action == "create-merged"
    mrid = CommunityEditsQueue.submit_request_sync(
        url,
        username,
        reviewer=username if merged else None,
        status=CommunityEditsQueue.STATUS["MERGED" if merged else "PENDING"],
        comment=comment,
        title=create_title(mr_type, olid_list),
        mr_type=mr_type,
    )
    if not mrid:
        raise RuntimeError(f"Creating the merge request for {url} returned no id")
    return mrid


def update_request(
    username: str,
    action: Literal["comment", "claim", "unassign", "approve", "decline"],
    mrid: int,
    comment: str | None = None,
) -> None:
    match action:
        case "comment":
            if not comment:
                raise ValueError("A comment needs text")
            CommunityEditsQueue.comment_request(mrid, username, comment)
        case "claim":
            result = CommunityEditsQueue.assign_request(mrid, username)
            if result.get("status") == "error":
                raise MergeRequestConflict(str(result["error"]))
        case "unassign":
            CommunityEditsQueue.unassign_request(mrid)
        case "approve":
            CommunityEditsQueue.update_request_status_sync(mrid, CommunityEditsQueue.STATUS["MERGED"], username, comment=comment)
        case "decline":
            CommunityEditsQueue.update_request_status_sync(mrid, CommunityEditsQueue.STATUS["DECLINED"], username, comment=comment)


def create_url(mr_type: int, olids: list[str], primary: str | None = None) -> str:
    if mr_type == CommunityEditsQueue.TYPE["WORK_MERGE"]:
        primary_param = f"&primary={primary}" if primary else ""
        return f"/works/merge?records={','.join(olids)}{primary_param}"
    elif mr_type == CommunityEditsQueue.TYPE["AUTHOR_MERGE"]:
        return f"/authors/merge?records={','.join(olids)}"
    return ""


def create_title(mr_type: int, olids: list[str]) -> str:
    if mr_type == CommunityEditsQueue.TYPE["WORK_MERGE"]:
        for olid in olids:
            book = site.get().get(f"/works/{olid}")
            if book and book.title:
                return book.title
    elif mr_type == CommunityEditsQueue.TYPE["AUTHOR_MERGE"]:
        for olid in olids:
            author = site.get().get(f"/authors/{olid}")
            if author and author.name:
                return author.name
    return "Unknown record"
