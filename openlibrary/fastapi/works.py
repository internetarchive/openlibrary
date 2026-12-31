"""The work pages."""

from __future__ import annotations

from collections import defaultdict
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from openlibrary import accounts
from openlibrary.core import formats
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.lending import get_availability
from openlibrary.core.observations import Observations
from openlibrary.fastapi.shared.dependencies import ClientIpDep  # noqa: TC001
from openlibrary.plugins.upstream.covers import IMAGE_KINDS, image_validator, upload_to_coverstore
from openlibrary.plugins.upstream.utils import get_coverstore_public_url
from openlibrary.utils.request_context import site, web_ctx_ip

router = APIRouter()


def _numeric_work_id(work_id: str) -> str:
    if not (work_id.isascii() and work_id.isdigit()):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return work_id


ObservationWorkId = Annotated[str, Depends(_numeric_work_id)]


@router.get("/works/OL{work_id}W/observations.json")
@router.get("/works/OL{work_id}W/observations")
def work_observations(work_id: ObservationWorkId) -> Response:
    if not (user := accounts.get_current_user()):
        return RedirectResponse("/account/login", status_code=status.HTTP_303_SEE_OTHER)

    username = user.key.split("/")[2]
    patron_observations = defaultdict(list)
    for record in Observations.get_patron_observations(username, work_id):
        kv_pair = Observations.get_key_value_pair(record["type"], record["value"])
        patron_observations[kv_pair.key].append(kv_pair.value)
    return JSONResponse(patron_observations)


@router.post("/works/OL{work_id}W/observations.json")
@router.post("/works/OL{work_id}W/observations")
def work_observations_add(work_id: ObservationWorkId, data: dict) -> Response:
    if not (user := accounts.get_current_user()):
        return RedirectResponse("/account/login", status_code=status.HTTP_303_SEE_OTHER)

    Observations.persist_observation(user.key.split("/")[-1], work_id, data["observation"], data["action"])
    return JSONResponse({"success": "Observations added"})


@router.delete("/works/OL{work_id}W/observations.json")
@router.delete("/works/OL{work_id}W/observations")
def work_observations_remove(work_id: ObservationWorkId) -> Response:
    if not (user := accounts.get_current_user()):
        return RedirectResponse("/account/login", status_code=status.HTTP_303_SEE_OTHER)

    username = user.key.split("/")[2]
    Observations.remove_observations(username, work_id)
    return JSONResponse({"success": "Observations removed"})


def _work_or_404(work_id: str) -> Any:
    if not (page := site.get().get(f"/works/OL{work_id}W")):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return page


def _work_data(request: Request, work_id: str, suffix: str) -> Response:
    page = _work_or_404(work_id)
    canonical = page.url() + suffix
    if request.url.path != canonical:
        url = request.url.replace(path=canonical)
        return RedirectResponse(f"{url.path}?{url.query}" if url.query else url.path, status_code=status.HTTP_301_MOVED_PERMANENTLY)
    data = page.dict() if hasattr(page, "dict") else dict(page)
    if suffix == ".json":
        return JSONResponse(data)
    return Response(formats.dump(data, "yml"), media_type="text/yaml")


def _work_rdf(page) -> Response:
    body = render_jinja_template("type/work/rdf.html.jinja", work=page)
    return Response(body, media_type="application/rdf+xml; charset=utf-8")


def _work_rdf_data(request: Request, work_id: str, suffix: str = "") -> Response:
    page = _work_or_404(work_id)
    canonical = page.url() + suffix
    if request.url.path != canonical:
        url = request.url.replace(path=canonical)
        return RedirectResponse(f"{url.path}?{url.query}" if url.query else url.path, status_code=status.HTTP_301_MOVED_PERMANENTLY)
    return _work_rdf(page)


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
    return _work_rdf_data(request, work_id)


@router.get("/works/OL{work_id}W/{name}.rdf")
def work_rdf_named(request: Request, work_id: str, name: str) -> Response:
    return _work_rdf_data(request, work_id, ".rdf")


def _format_work_data(work) -> dict:
    d = dict(work)

    key = work.get("key", "")
    if not key.startswith("/works/"):
        key = "/works/" + key

    d["url"] = key
    d["title"] = work.get("title", "")

    if "author_key" in work and "author_name" in work:
        d["authors"] = [{"key": key, "name": name} for key, name in zip(work["author_key"], work["author_name"])]

    if "cover_edition_key" in work:
        coverstore_url = get_coverstore_public_url()
        d["cover_url"] = f"{coverstore_url}/b/olid/{work['cover_edition_key']}-M.jpg"

    if work.get("ia"):
        d["read_url"] = "//archive.org/stream/" + work["ia"][0]
    return d


@router.get("/works/OL{work_id}W/widget")
def work_widget(request: Request, work_id: str) -> Response:
    page = _work_or_404(work_id)
    item = _format_work_data(page)
    olid = page.key.rsplit("/", maxsplit=1)[-1]
    item["olid"] = olid
    item["availability"] = get_availability("openlibrary_work", [olid]).get(olid)
    item["authors"] = [{"key": a.key, "name": a.name or None} for a in page.get_authors()]
    canonical_link = str(request.base_url).rstrip("/") + request.url.path[: request.url.path.rfind("/")]
    body = render_jinja_template(
        "widget.html.jinja",
        item=item,
        canonical_url=lambda uri: "//" + request.url.netloc + uri,
        canonical_link=canonical_link,
    )
    return HTMLResponse(body)


@router.post("/works/OL{work_id}W/add-cover")
def work_add_cover(
    work_id: str,
    client_ip: ClientIpDep,
    file: Annotated[UploadFile | None, File()] = None,
    url: Annotated[str, Form()] = "",
) -> Response:
    page = _work_or_404(work_id)
    user = accounts.get_current_user()
    if user and user.is_read_only():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Patron not permitted to upload images")

    kind = IMAGE_KINDS["/type/work"]
    data = None
    if file is not None and (file_data := file.file) and file_data.read(1):
        file_data.seek(0)
        validator = image_validator()
        try:
            validator.validate_extension(file.filename)
            validator.validate_size(file_data)
            validator.validate_image(file_data)
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
        data = file_data

    if url.strip() == "https://":
        url = ""

    olid = page.key.rsplit("/", maxsplit=1)[-1]
    result = upload_to_coverstore(kind.category, olid, data=data, source_url=url, author_key=user.key if user else None, ip=client_ip)
    if not (coverid := result.get("id")):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=result.get("message") or result.get("error") or "Upload failed")
    with web_ctx_ip(client_ip):
        kind.save(page, [coverid] + [image.id for image in kind.images(page)], new_id=coverid, url=url or None)
    return HTMLResponse(f'<p class="imageSaved" data-image-id="{coverid}">Saved!</p>')
