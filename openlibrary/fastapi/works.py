"""The work JSON API."""

from __future__ import annotations

import json

from fastapi import APIRouter, Response

from openlibrary.core import formats
from openlibrary.utils.request_context import site

router = APIRouter()


def _json(data: object, status_code: int = 200) -> Response:
    return Response(formats.dump(data, "json"), status_code=status_code, media_type="application/json")


def _history(key: str, author: str | None, offset: str | None, limit: str | None) -> Response:
    """The versions of ``key``, newest first, without their IP addresses."""
    params = {"author": author, "offset": offset, "limit": limit}
    query = {"key": key, "sort": "-created", **{name: value for name, value in params.items() if value}}
    versions = site.get()._request("/versions", "GET", {"query": json.dumps(query)})
    for version in versions:
        version.pop("ip", None)
    return _json(versions)


@router.get("/works/OL{work_id}W.json")
def work_json(
    work_id: str, v: int | None = None, m: str | None = None, author: str | None = None, offset: str | None = None, limit: str | None = None
) -> Response:
    key = f"/works/OL{work_id}W"
    if m == "history":
        return _history(key, author, offset, limit)
    if m or not (page := site.get().get(key, revision=v)):
        return _json({"error": "notfound", "key": key}, status_code=404)
    return _json(page.dict())
