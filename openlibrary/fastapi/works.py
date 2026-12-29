"""The work YAML and RDF formats."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool

from infogami.utils.view import safeint
from openlibrary.core import formats
from openlibrary.core.jinja import render_jinja_template
from openlibrary.fastapi.webpy_in_process import serve_webpy
from openlibrary.utils.request_context import site

router = APIRouter()


def _work_or_404(work_id: str, revision: int | None = None) -> Any:
    page = site.get().get(f"/works/OL{work_id}W", revision)
    if not page:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return page


def _render_work_yml(work_id: str, revision: int | None) -> str:
    page = _work_or_404(work_id, revision)
    return formats.dump(page.dict(), "yml")


def _render_work_rdf(work_id: str) -> str:
    page = _work_or_404(work_id)
    return render_jinja_template("type/work/rdf.html.jinja", work=page)


@router.get("/works/OL{work_id}W.yml")
async def work_yml(request: Request, work_id: str, v: str | None = None, text: str | None = None) -> Response:
    if "m" in request.query_params:
        return await serve_webpy(request)
    body = await run_in_threadpool(_render_work_yml, work_id, safeint(v, None))
    media_type = "text/plain" if (text or "").lower() == "true" else "text/x-yaml"
    return Response(body, media_type=media_type)


@router.get("/works/OL{work_id}W.rdf")
async def work_rdf(request: Request, work_id: str) -> Response:
    if request.query_params.get("m", "view") != "view":
        return await serve_webpy(request)
    body = await run_in_threadpool(_render_work_rdf, work_id)
    return Response(body, media_type="application/rdf+xml; charset=utf-8")
