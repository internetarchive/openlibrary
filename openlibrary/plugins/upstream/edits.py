"""Helpers for community edit (merge) requests."""

from typing import Literal

from openlibrary.core.edits import CommunityEditsQueue, get_status_for_view
from openlibrary.utils.request_context import site


def response(status="ok", **kwargs):
    return {"status": status, **kwargs}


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


def create_request(
    username: str,
    action: Literal["create-pending", "create-merged"],
    mr_type: int,
    olids: str,
    comment: str | None = None,
    primary: str | None = None,
) -> dict:
    olid_list = olids.split(",")
    title = create_title(mr_type, olid_list)
    url = create_url(mr_type, olid_list, primary=primary)

    if mr_type in CommunityEditsQueue.TYPE.values() and CommunityEditsQueue.exists_sync(url):
        return response(status="error", error="A merge request for these items already exists.")

    if action == "create-merged":
        result = CommunityEditsQueue.submit_request_sync(
            url, username, title=title, comment=comment, reviewer=username, status=CommunityEditsQueue.STATUS["MERGED"], mr_type=mr_type
        )
    else:
        result = CommunityEditsQueue.submit_request_sync(url, username, title=title, comment=comment, mr_type=mr_type)
    return response(id=result) if result else response(status="error", error="Request creation failed.")


def update_request(
    username: str,
    action: Literal["comment", "claim", "unassign", "approve", "decline"],
    mrid: int,
    comment: str | None = None,
) -> dict:
    match action:
        case "comment":
            if not comment:
                return response(status="error", error="No comment sent in request.")
            CommunityEditsQueue.comment_request(mrid, username, comment)
            return response()
        case "claim":
            return response(**CommunityEditsQueue.assign_request(mrid, username))
        case "unassign":
            CommunityEditsQueue.unassign_request(mrid)
            return response(newStatus=get_status_for_view(CommunityEditsQueue.STATUS["PENDING"]))
        case "approve":
            CommunityEditsQueue.update_request_status_sync(mrid, CommunityEditsQueue.STATUS["MERGED"], username, comment=comment)
            return response()
        case "decline":
            CommunityEditsQueue.update_request_status_sync(mrid, CommunityEditsQueue.STATUS["DECLINED"], username, comment=comment)
            return response()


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
