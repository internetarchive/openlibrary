"""The work JSON API."""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, field_validator

from openlibrary.core import formats, infobase_async

router = APIRouter()


class WorkJsonQuery(BaseModel):
    """What the work's .json takes. A number that isn't one falls back to its default rather than being a 422, as it did in web.py."""

    v: int | None = None
    m: str | None = None
    author: str | None = None
    offset: int = 0
    limit: int = 20

    @field_validator("v", "offset", "limit", mode="before")
    @classmethod
    def _number_or_default(cls, value: Any, info) -> int | None:
        try:
            return int(value)
        except TypeError, ValueError:
            return cls.model_fields[info.field_name].default

    @field_validator("author", mode="after")
    @classmethod
    def _no_empty_author(cls, value: str | None) -> str | None:
        return value or None


def _not_found(key: str) -> Response:
    return _json({"error": "notfound", "key": key}, status_code=404)


def _json(data: object, status_code: int = 200) -> Response:
    return Response(formats.dump(data, "json"), status_code=status_code, media_type="application/json")


@router.get("/works/OL{work_id}W.json")
async def work_json(work_id: str, query: Annotated[WorkJsonQuery, Query()]) -> Response:
    key = f"/works/OL{work_id}W"
    if not (work_id.isascii() and work_id.isdigit()):
        return _not_found(key)
    if query.m == "history":
        versions = await infobase_async.get_versions(key, query.author, query.offset, query.limit)
        # web.py serializes datetimes with str(), not isoformat()
        return Response(json.dumps(versions, default=str), media_type="application/json")
    if query.m:
        return _not_found(key)
    if query.v is not None:
        doc = (await infobase_async.get_revisions([(key, query.v)])).get((key, query.v))
    else:
        doc = await infobase_async.get(key)
    return _json(doc) if doc is not None else _not_found(key)
