"""Endpoints behind the cover manager dialog (`<ol-cover-manager>`).

Each doc type gets the same two routes: list its images, and save the dialog's
changes. Save carries any new files itself and stores them only once the rest of
the save has been checked, so closing the dialog leaves nothing in the coverstore.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Path, UploadFile, status
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field, ValidationError, model_validator

from infogami.infobase import client
from openlibrary.accounts import get_current_user
from openlibrary.fastapi.auth import AuthenticatedUser, require_authenticated_user
from openlibrary.fastapi.shared.dependencies import ClientIpDep  # noqa: TC001
from openlibrary.plugins.upstream.covers import (
    IMAGE_KINDS,
    apply_cover_changes,
    check_selection,
    cover_manager_state,
    image_validator,
    upload_to_coverstore,
)
from openlibrary.utils.request_context import site, web_ctx_ip

router = APIRouter(tags=["covers"])

AuthDep = Annotated[AuthenticatedUser, Depends(require_authenticated_user)]
EditionId = Annotated[str, Path(pattern=r"^OL\d+M$")]
WorkId = Annotated[str, Path(pattern=r"^OL\d+W$")]
AuthorId = Annotated[str, Path(pattern=r"^OL\d+A$")]
FilesForm = Annotated[list[UploadFile] | None, File()]

MAX_UPLOADS = 10
# Under the proxy's 50 MB request limit (docker/nginx.conf), with room for the rest of the form.
MAX_TOTAL_BYTES = 40 * 1024 * 1024


class CoverAddedBy(BaseModel):
    key: str
    name: str


class CoverItem(BaseModel):
    """One image in the dialog; `id` is "img:<cover id>", or "suggestion:<name>" for an image not stored yet."""

    id: str
    kind: Literal["upload", "archive_cover", "archive_title", "amazon", "wikidata", "edition"]
    image_id: int | None = None
    suggestion: str | None = None
    isbn: str | None = None
    # An edition cover's publisher and date.
    details: list[str] | None = None
    thumb: str
    # A larger copy for the dialog's cover column; suggestions use `thumb`.
    preview: str | None = None
    added_by: CoverAddedBy | None = None
    created: str | None = None
    # The original image's size, from the coverstore.
    width: int | None = None
    height: int | None = None


class EditionSummary(BaseModel):
    title: str | None = None
    authors: list[str] = []
    publishers: list[str] = []
    year: str | None = None
    format: str | None = None
    languages: list[str] = []


class CoverManagerState(BaseModel):
    key: str
    current: str | None
    suggested: str | None = None
    items: list[CoverItem]
    # Only on an edition: what the dialog shows to say which edition the cover is for.
    edition: EditionSummary | None = None


Reason = Literal["wrong", "better", "not_front", "other"]


class SaveCoversBody(BaseModel):
    """The new cover: an image the record has, a suggestion to copy in, or one of the files sent with it (`upload`, an index).

    With none of them, the first image left is the cover, or the record has none.
    """

    image_id: int | None = None
    suggestion: str | None = None
    upload: int | None = Field(None, ge=0)
    removed: list[int] = Field([], max_length=100)
    # Why the old cover is being replaced; kept on the edit.
    reason: Reason | None = None
    reason_note: str = Field("", max_length=200)

    @model_validator(mode="after")
    def _one_selection(self) -> SaveCoversBody:
        if sum(x is not None for x in (self.image_id, self.suggestion, self.upload)) > 1:
            raise ValueError("Send at most one of image_id, suggestion or upload")
        return self


class SaveCoversResponse(BaseModel):
    cover_id: int | None


def _get_doc(key: str):
    doc = site.get().get(key)
    if not doc or doc.type.key not in IMAGE_KINDS:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return doc


def _get_writable_doc(key: str):
    doc = _get_doc(key)
    user = get_current_user()
    if not user or user.is_read_only():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Patron not permitted to change images")
    if not site.get().can_write(key):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied")
    return doc, user


def _state(key: str) -> CoverManagerState:
    return CoverManagerState.model_validate(cover_manager_state(_get_doc(key)))


def _save_form(
    image_id: Annotated[int | None, Form()] = None,
    suggestion: Annotated[str | None, Form()] = None,
    upload: Annotated[int | None, Form()] = None,
    removed: Annotated[list[int] | None, Form()] = None,
    reason: Annotated[Reason | None, Form()] = None,
    reason_note: Annotated[str, Form()] = "",
) -> SaveCoversBody:
    """The save's form fields, beside the new image files; `removed` repeats once per image id."""
    try:
        return SaveCoversBody(image_id=image_id, suggestion=suggestion, upload=upload, removed=removed or [], reason=reason, reason_note=reason_note)
    except ValidationError as e:
        raise RequestValidationError([{**error, "loc": ("body", *error["loc"])} for error in e.errors()])


SaveForm = Annotated[SaveCoversBody, Depends(_save_form)]


def _store_uploads(doc, files: list[UploadFile], user, client_ip: str) -> list[int]:
    """Check every file before storing any, so a bad one leaves nothing behind."""
    if len(files) > MAX_UPLOADS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Send at most {MAX_UPLOADS} images")
    if sum(file.size or 0 for file in files) > MAX_TOTAL_BYTES:
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="The images are too large together")
    validator = image_validator()
    for file in files:
        try:
            validator.validate_extension(file.filename or "")
            validator.validate_size(file.file)
            validator.validate_image(file.file)
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail=str(e))

    category = IMAGE_KINDS[doc.type.key].category
    olid = doc.key.rsplit("/", maxsplit=1)[-1]
    ids = []
    for file in files:
        result = upload_to_coverstore(category, olid, data=file.file, author_key=user.key, ip=client_ip)
        if not (image_id := result.get("id")):
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=result.get("message") or result.get("error") or "Upload failed")
        ids.append(int(image_id))
    return ids


def _save(key: str, body: SaveCoversBody, files: list[UploadFile], client_ip: str) -> SaveCoversResponse:
    doc, user = _get_writable_doc(key)
    if body.upload is not None and body.upload >= len(files):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="upload is not one of the files sent")
    try:
        with web_ctx_ip(client_ip):
            if files:
                check_selection(doc, image_id=body.image_id, suggestion=body.suggestion)
            uploaded = _store_uploads(doc, files, user, client_ip)
            cover_id = apply_cover_changes(
                doc,
                image_id=uploaded[body.upload] if body.upload is not None else body.image_id,
                suggestion=body.suggestion,
                added=uploaded,
                removed=body.removed,
                user=user,
                ip=client_ip,
                reason=body.reason,
                reason_note=body.reason_note,
            )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(e))
    except client.ClientException as e:
        raise HTTPException(status_code=int(e.status.split()[0]), detail=str(e))
    return SaveCoversResponse(cover_id=cover_id)


@router.get("/books/{olid}/covers.json", response_model=CoverManagerState)
def edition_covers(olid: EditionId, _: AuthDep) -> CoverManagerState:
    return _state(f"/books/{olid}")


@router.get("/works/{olid}/covers.json", response_model=CoverManagerState)
def work_covers(olid: WorkId, _: AuthDep) -> CoverManagerState:
    return _state(f"/works/{olid}")


@router.get("/authors/{olid}/photos.json", response_model=CoverManagerState)
def author_photos(olid: AuthorId, _: AuthDep) -> CoverManagerState:
    return _state(f"/authors/{olid}")


@router.post("/books/{olid}/covers.json", response_model=SaveCoversResponse)
def edition_covers_save(olid: EditionId, body: SaveForm, client_ip: ClientIpDep, _: AuthDep, files: FilesForm = None) -> SaveCoversResponse:
    return _save(f"/books/{olid}", body, files or [], client_ip)


@router.post("/works/{olid}/covers.json", response_model=SaveCoversResponse)
def work_covers_save(olid: WorkId, body: SaveForm, client_ip: ClientIpDep, _: AuthDep, files: FilesForm = None) -> SaveCoversResponse:
    return _save(f"/works/{olid}", body, files or [], client_ip)


@router.post("/authors/{olid}/photos.json", response_model=SaveCoversResponse)
def author_photos_save(olid: AuthorId, body: SaveForm, client_ip: ClientIpDep, _: AuthDep, files: FilesForm = None) -> SaveCoversResponse:
    return _save(f"/authors/{olid}", body, files or [], client_ip)
