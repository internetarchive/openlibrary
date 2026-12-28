"""The work JSON API."""

from __future__ import annotations

import json

from fastapi import APIRouter, Response

from openlibrary.core import formats, infobase_async

router = APIRouter()


def _json(data: object, status_code: int = 200) -> Response:
    return Response(formats.dump(data, "json"), status_code=status_code, media_type="application/json")


def _int(value: str | None, default: int | None) -> int | None:
    try:
        return int(value) if value is not None else default
    except ValueError:
        return default


@router.get("/works/OL{work_id}W.json")
async def work_json(
    work_id: str, v: str | None = None, m: str | None = None, author: str | None = None, offset: str | None = None, limit: str | None = None
) -> Response:
    key = f"/works/OL{work_id}W"
    if not (work_id.isascii() and work_id.isdigit()):
        return _json({"error": "notfound", "key": key}, status_code=404)
    if m == "history":
        versions = await infobase_async.get_versions(key, author or None, _int(offset, 0) or 0, _int(limit, 20) or 0)
        # web.py serializes datetimes with str(), not isoformat()
        return Response(json.dumps(versions, default=str), media_type="application/json")
    if m:
        return _json({"error": "notfound", "key": key}, status_code=404)
    if (revision := _int(v, None)) is not None:
        doc = (await infobase_async.get_revisions([(key, revision)])).get((key, revision))
    else:
        doc = await infobase_async.get(key)
    if doc is None:
        return _json({"error": "notfound", "key": key}, status_code=404)
    return _json(doc)
