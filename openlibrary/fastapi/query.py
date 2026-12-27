"""`/query.json`: the Infobase thing query API."""

from __future__ import annotations

import json
import re

from fastapi import APIRouter, Request, Response

from infogami.infobase.client import ClientException
from openlibrary.utils.request_context import site

router = APIRouter()

_JSONP_CALLBACK = re.compile(r"^[a-zA-Z_$][a-zA-Z0-9_$.]*$")


def _make_query(params: dict[str, str]) -> dict[str, str | None]:
    """Match infogami.api.code.make_query: drop private params and turn empty ones into null."""
    return {key: value or None for key, value in params.items() if not key.startswith("_")}


@router.api_route("/query.json", methods=["GET", "HEAD"])
def query_json(request: Request) -> Response:
    params = dict(request.query_params.multi_items())

    callback = params.pop("callback", None)
    raw_query = params.pop("query", None)
    query = raw_query or json.dumps(_make_query(params))
    content_type = "text/plain" if params.get("text", "").lower() == "true" else "application/json"

    try:
        current_site = site.get()
        body = current_site._conn.request(current_site.name, "/things", "GET", {"query": query, "details": "true"})
    except ClientException as e:
        detail = e.json or str(e)
        if isinstance(detail, bytes):
            detail = detail.decode()
        elif not isinstance(detail, str):
            detail = json.dumps(detail)
        return Response(content=detail, status_code=int(e.status.split()[0]), headers={"Content-Type": content_type})

    if callback and _JSONP_CALLBACK.match(callback):
        body = f"{callback}({body});"
    return Response(content=body, headers={"Content-Type": content_type})
