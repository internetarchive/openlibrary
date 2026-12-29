"""The .json of a document: what infogami serves for any key, with ``?v=`` for a revision and ``?m=`` for a mode."""

from __future__ import annotations

import json
import re
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ValidationInfo, field_validator

from openlibrary.core import infobase_async
from openlibrary.fastapi.shared.nonblocking import nonblocking

router = APIRouter()

# Infogami views that have no JSON form. Any other ?m= is dropped by a redirect.
_MODES_WITHOUT_JSON = frozenset({"diff", "edit", "permission", "backlinks", "revert"})


class DocumentJsonQuery(BaseModel):
    """What a document's .json takes. A number that isn't one falls back to its default rather than being a 422, as it did in web.py."""

    v: int | None = None
    m: str | None = None
    author: str | None = None
    offset: int = 0
    limit: int = 20
    callback: str | None = None

    @field_validator("v", "offset", "limit", mode="before")
    @classmethod
    def _number_or_default(cls, value: Any, info: ValidationInfo) -> int | None:
        try:
            return int(value)
        except TypeError, ValueError:
            return cls.model_fields[info.field_name].default

    @field_validator("author", mode="after")
    @classmethod
    def _no_empty_author(cls, value: str | None) -> str | None:
        return value or None


# Keys like /works/OL1W, whose number must be ASCII digits, and /people/<username>.
_VALID_KEY = re.compile(r"/[a-z]+/OL\d+[A-Z]|/people/[^/\x00-\x1f]+", re.ASCII)


# A callback name the page can call; anything else is ignored, as in web.py.
_JSONP_CALLBACK = re.compile(r"[a-zA-Z_$][a-zA-Z0-9_$.]*")


def _json(data: object, query: DocumentJsonQuery) -> Response:
    # web.py serializes datetimes with str(), not isoformat()
    body = json.dumps(data, default=str)
    if query.callback and _JSONP_CALLBACK.fullmatch(query.callback):
        body = f"{query.callback}({body});"
    return Response(body, media_type="application/json")


def _not_found(key: str) -> Response:
    return JSONResponse({"error": "notfound", "key": key}, status_code=404)


async def document_json(request: Request, key: str, query: DocumentJsonQuery) -> Response:
    if not _VALID_KEY.fullmatch(key):
        return _not_found(key)
    if query.m == "history":
        versions = await infobase_async.get_versions(key, query.author, query.offset, query.limit)
        return _json(versions, query)
    if query.m in _MODES_WITHOUT_JSON:
        return Response(status_code=status.HTTP_406_NOT_ACCEPTABLE)
    if query.m:
        url = request.url.remove_query_params("m")
        return RedirectResponse(f"{url.path}?{url.query}" if url.query else url.path, status_code=status.HTTP_303_SEE_OTHER)
    if query.v is not None:
        doc = (await infobase_async.get_revisions([(key, query.v)])).get((key, query.v))
    else:
        doc = await infobase_async.get(key)
    return _json(doc, query) if doc is not None else _not_found(key)


@nonblocking
@router.get("/works/OL{work_id}W.json")
async def work_json(request: Request, work_id: str, query: Annotated[DocumentJsonQuery, Query()]) -> Response:
    return await document_json(request, f"/works/OL{work_id}W", query)


@nonblocking
@router.get("/books/OL{edition_id}M.json")
async def edition_json(request: Request, edition_id: str, query: Annotated[DocumentJsonQuery, Query()]) -> Response:
    return await document_json(request, f"/books/OL{edition_id}M", query)


@nonblocking
@router.get("/authors/OL{author_id}A.json")
async def author_json(request: Request, author_id: str, query: Annotated[DocumentJsonQuery, Query()]) -> Response:
    return await document_json(request, f"/authors/OL{author_id}A", query)


@nonblocking
@router.get("/people/{username}.json")
async def person_json(request: Request, username: str, query: Annotated[DocumentJsonQuery, Query()]) -> Response:
    return await document_json(request, f"/people/{username}", query)
