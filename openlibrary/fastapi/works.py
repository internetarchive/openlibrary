"""The work pages."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse

from openlibrary.core import formats
from openlibrary.core.jinja import render_jinja_template
from openlibrary.utils.request_context import site

router = APIRouter()


def _work_or_404(work_id: str) -> Any:
    page = site.get().get(f"/works/OL{work_id}W")
    if not page or page.type.key == "/type/delete":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return page


def _canonical_redirect(request: Request, page: Any, suffix: str) -> RedirectResponse | None:
    canonical = page.url() + suffix
    if request.url.path != canonical:
        url = request.url.replace(path=canonical)
        return RedirectResponse(f"{url.path}?{url.query}" if url.query else url.path, status_code=status.HTTP_301_MOVED_PERMANENTLY)
    return None


def _work_data(request: Request, work_id: str, suffix: str) -> Response:
    page = _work_or_404(work_id)
    if redirect := _canonical_redirect(request, page, suffix):
        return redirect
    data = page.dict()
    if suffix == ".json":
        return Response(formats.dump(data, "json"), media_type="application/json")
    return Response(formats.dump(data, "yml"), media_type="text/yaml")


def _work_rdf_data(request: Request, work_id: str, suffix: str = "") -> Response:
    page = _work_or_404(work_id)
    if redirect := _canonical_redirect(request, page, suffix):
        return redirect
    body = render_jinja_template("type/work/rdf.html.jinja", work=page)
    return Response(body, media_type="application/rdf+xml; charset=utf-8")


@router.get("/works/OL{work_id}W.json")
def work_json(request: Request, work_id: str) -> Response:
    return _work_data(request, work_id, ".json")


@router.get("/works/OL{work_id}W/{name}.json")
def work_json_named(request: Request, work_id: str, name: str) -> Response:
    return _work_data(request, work_id, ".json")


@router.get("/works/OL{work_id}W.yml")
def work_yml(request: Request, work_id: str) -> Response:
    return _work_data(request, work_id, ".yml")


@router.get("/works/OL{work_id}W/{name}.yml")
def work_yml_named(request: Request, work_id: str, name: str) -> Response:
    return _work_data(request, work_id, ".yml")


@router.get("/works/OL{work_id}W.rdf")
def work_rdf(request: Request, work_id: str) -> Response:
    return _work_rdf_data(request, work_id, ".rdf")


@router.get("/works/OL{work_id}W/{name}.rdf")
def work_rdf_named(request: Request, work_id: str, name: str) -> Response:
    return _work_rdf_data(request, work_id, ".rdf")
