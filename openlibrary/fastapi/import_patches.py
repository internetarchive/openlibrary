"""FastAPI endpoints for the v1 Imports *Patches* API.

``POST /api/import/patches`` is the general, review-by-default write path: any
authenticated account (archive.org S3 keys *or* a logged-in session) submits one
Patch as ``application/json`` or many as ``application/x-ndjson``; each carries a
Book Record and lands in a Batch as ``needs_review`` for a human to approve. A
submit returns ``201 Created`` with a ``Location`` to poll (receipt per line for
a bulk submit); ``?preview=true`` makes it a dry run that writes nothing.
``GET /api/import/patches/{patch_id}`` fetches one; ``GET /api/import/patches``
lists your Patches (``?scope=all`` widens it for privileged accounts). Errors are
``problem+json`` (RFC 9457).

The legacy privileged ``POST /api/import`` (``can_write`` queue-skip, straight to
the Catalog) is unchanged and lives in ``plugins/importapi/code.py``.

Contract: the Imports developer portal (``/developers/imports``) and epic #13775.
Service/routing logic is in :mod:`openlibrary.core.import_patches`.
"""

from __future__ import annotations

import json
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError

from openlibrary.accounts import get_current_user
from openlibrary.catalog import add_book
from openlibrary.core import import_patches
from openlibrary.plugins.importapi.import_validator import import_validator
from openlibrary.utils.request_context import site

logger = logging.getLogger("openlibrary.import_patches")

router = APIRouter(tags=["import"])

#: Problem ``type`` URIs dereference here (the error-vocabulary docs).
ERROR_BASE = "https://openlibrary.org/dev/imports/errors"

NDJSON_MEDIA_TYPE = "application/x-ndjson"
PROBLEM_MEDIA_TYPE = "application/problem+json"

#: Upper bound on a Patch `uuid` (the client's idempotency key, stored as `ia_id`).
#: Generous enough for a URL or a prefixed id, bounded so a bad key can't bloat a row.
_MAX_UUID_LEN = 255

#: Human-readable titles for the shared imports error vocabulary.
_ERROR_TITLES = {
    "missing-required-field": "Missing required field",
    "invalid-value": "Invalid value",
    "invalid-uuid": "Invalid idempotency key",
    "type-error": "Malformed record",
    "unrecognized-import-format": "Unrecognized import format",
    "bad-request": "Bad request",
    "not-authenticated": "Authentication required",
    "forbidden": "Insufficient permissions",
    "not-found": "Not found",
    "not-implemented": "Not implemented yet",
    "service-unavailable": "Service temporarily unavailable",
    "unhandled-exception": "Unexpected server error",
}


# --- problem+json (RFC 9457) ------------------------------------------------


class ImportsProblem(Exception):
    """An imports error carried to the client as ``application/problem+json``.

    Registered with an app-level handler (see :func:`imports_problem_handler`),
    so raising it anywhere in the request yields one consistent error shape.
    """

    def __init__(self, status: int, code: str, detail: str, uuid: str | None = None):
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail
        self.uuid = uuid

    def body(self) -> dict[str, Any]:
        problem: dict[str, Any] = {
            "type": f"{ERROR_BASE}/{self.code}",
            "title": _ERROR_TITLES.get(self.code, self.code),
            "status": self.status,
            "detail": self.detail,
        }
        if self.uuid is not None:
            problem["uuid"] = self.uuid
        return problem


async def imports_problem_handler(_request: Request, exc: Exception) -> JSONResponse:
    """Render an :class:`ImportsProblem` as ``application/problem+json``."""
    assert isinstance(exc, ImportsProblem)
    return JSONResponse(status_code=exc.status, content=exc.body(), media_type=PROBLEM_MEDIA_TYPE)


# --- OpenAPI schemas --------------------------------------------------------


class PatchReceipt(BaseModel):
    """The receipt returned when a Patch is queued."""

    patch_id: str = Field(description="The id to poll at /api/import/patches/{patch_id}.")
    batch_id: int = Field(description="The Batch this Patch landed in.")
    project: str = Field(description="The Project the Batch belongs to.")
    status: str = Field(description="The Patch's status — `needs_review` on submit.")
    uuid: str = Field(description="The idempotency key (echoed, or minted if you omitted it).")


class Patch(BaseModel):
    """A Patch as fetched or listed."""

    patch_id: str
    batch_id: int
    status: str
    uuid: str
    submitter: str | None = None
    project: str | None = None
    ol_key: str | None = Field(default=None, description="The record created/matched, once applied.")
    error: str | None = Field(default=None, description="The failure reason, if the Courier could not apply it.")


class PatchList(BaseModel):
    """A page of Patches."""

    total: int
    scope: str = Field(description="`mine` or `all`.")
    patches: list[Patch]


class Problem(BaseModel):
    """RFC 9457 problem+json error body."""

    type: str
    title: str
    status: int
    detail: str
    uuid: str | None = None


_PROBLEM_RESPONSE = {
    "model": Problem,
    "content": {PROBLEM_MEDIA_TYPE: {}},
    "description": "problem+json error (RFC 9457).",
}


# --- auth -------------------------------------------------------------------


class ImportAccount(BaseModel):
    """The authenticated submitter: a username plus whether it may use ``?scope=all``."""

    username: str
    is_privileged: bool


def _privileged(username: str) -> bool:
    """Whether ``username`` may widen a listing (librarian or higher)."""
    try:
        user = site.get().get(f"/people/{username}")
    except Exception:  # noqa: BLE001
        return False
    return bool(user and user.is_librarian_or_higher())


def _account_from_s3(request: Request) -> ImportAccount | None:
    """Resolve an ``Authorization: LOW access:secret`` header to an OL account, or ``None``."""
    from openlibrary.accounts.model import InternetArchiveAccount, OpenLibraryAccount  # noqa: PLC0415

    auth_header = request.headers.get("authorization", "")
    if "LOW " not in auth_header:
        return None
    try:
        _, keys = auth_header.split("LOW ", 1)
        access, secret = (part.strip() for part in keys.split(":", 1))
    except ValueError:
        raise ImportsProblem(400, "bad-request", "Malformed Authorization header; expected 'LOW access:secret'.")

    try:
        xauth = InternetArchiveAccount.s3auth(access, secret)
    except Exception as e:  # noqa: BLE001
        # s3auth handles 4xx/JSON errors itself; a transport failure (the IA auth
        # service unreachable) would otherwise escape as a bare 500.
        logger.warning("S3 auth service unreachable: %r", e)
        raise ImportsProblem(503, "service-unavailable", "Could not verify S3 credentials right now; please retry.")
    if "error" in xauth:
        return None
    ol_account = OpenLibraryAccount.get_by_link(xauth.get("itemname", ""))
    if not ol_account:
        return None
    return ImportAccount(username=ol_account.username, is_privileged=_privileged(ol_account.username))


def require_import_account(request: Request) -> ImportAccount:
    """Authenticate the submitter: a logged-in session, or archive.org S3 keys.

    A plain ``def`` so FastAPI runs it in the threadpool — ``get_current_user``
    and the S3 auth call both block. No new auth scheme: this is the settled v1
    pair (S3 keys + login).
    """
    if user := get_current_user():
        username = user.key.removeprefix("/people/")
        return ImportAccount(username=username, is_privileged=bool(user.is_librarian_or_higher()))
    if account := _account_from_s3(request):
        return account
    raise ImportsProblem(401, "not-authenticated", "Submit requires a logged-in session or archive.org S3 keys.")


ImportAccountDep = Annotated[ImportAccount, Depends(require_import_account)]


# --- parsing & validation ---------------------------------------------------


def _parse_envelopes(body: bytes, content_type: str) -> list[dict]:
    """Parse the request body into a list of Patch envelopes (one, or many for ndjson).

    An ndjson body is one envelope per non-blank line; any other body is a single
    JSON envelope. A JSON array is also accepted as a bulk submit, for ergonomics.
    """
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        raise ImportsProblem(400, "bad-request", "Request body is not valid UTF-8.")
    if NDJSON_MEDIA_TYPE in content_type or "ndjson" in content_type or "jsonl" in content_type:
        envelopes = []
        for lineno, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                envelopes.append(json.loads(line))
            except json.JSONDecodeError as e:
                raise ImportsProblem(400, "bad-request", f"Line {lineno} is not valid JSON: {e}.")
        if not envelopes:
            raise ImportsProblem(400, "bad-request", "An ndjson submit must carry at least one Patch.")
        return envelopes

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as e:
        raise ImportsProblem(400, "bad-request", f"Body is not valid JSON: {e}.")
    if isinstance(parsed, list):
        return parsed
    return [parsed]


def _check_uuid(uuid: Any) -> str | None:
    """Validate an envelope's optional ``uuid`` (idempotency key) BEFORE any write.

    The ``uuid`` becomes the Patch's ``ia_id`` (its per-batch dedup key), so it must
    be a plain, non-empty, bounded string. A non-string (an object, a number) would
    otherwise slip past record validation and only fail deep in ``create_patch`` at
    write time — as a bare 500, and in a bulk submit after earlier rows had already
    been written. Catch it here so a bad key is a 422 that writes nothing.
    """
    if uuid is None:
        return None
    if not isinstance(uuid, str) or not uuid.strip() or len(uuid) > _MAX_UUID_LEN:
        # Don't echo the offending value back as the problem's `uuid` — it is not a
        # valid key, and a non-string would violate the problem+json schema.
        raise ImportsProblem(422, "invalid-uuid", f"A Patch `uuid` must be a non-empty string of at most {_MAX_UUID_LEN} characters (your idempotency key).")
    return uuid


def _record_and_uuid(envelope: Any) -> tuple[dict, str | None]:
    """Pull ``(record, uuid)`` out of one Patch envelope, raising on a bad shape."""
    if not isinstance(envelope, dict):
        raise ImportsProblem(422, "type-error", "A Patch must be a JSON object with a `patch`.")
    # Validate the idempotency key first: the envelope's own errors below echo it
    # back as the problem's `uuid`, which must itself be a valid key.
    uuid = _check_uuid(envelope.get("uuid"))
    if "patch" not in envelope:
        raise ImportsProblem(422, "missing-required-field", "A Patch envelope must carry `patch` (the Book Record).", uuid=uuid)
    record = envelope["patch"]
    if not isinstance(record, dict):
        raise ImportsProblem(422, "type-error", "A Patch's `patch` must be a Book Record object.", uuid=uuid)
    return record, uuid


def _validate_record(record: dict, uuid: str | None) -> None:
    """Validate a Book Record the way the create path does, as a problem+json gate.

    ``import_validator().validate`` runs pydantic model-validators that assume the
    field types they inspect (``source_record.split(":")``, iterating ``authors``).
    A wrong-typed field makes those raise ``TypeError``/``AttributeError``, which
    pydantic does NOT wrap in ``ValidationError`` — so catch broadly and map every
    rejection to a 422 problem+json rather than letting it escape as a bare 500.
    """
    try:
        import_validator().validate(record)
    except ValidationError as e:
        if errors := e.errors():
            first = errors[0]
            field = ".".join(str(p) for p in first.get("loc", ())) or "record"
            msg = first.get("msg", "failed validation")
        else:
            field, msg = "record", "failed validation"
        raise ImportsProblem(422, "invalid-value", f"{field}: {msg}.", uuid=uuid)
    except TypeError, AttributeError, ValueError:
        # A field of the wrong type tripped a validator before schema checks.
        # Don't surface the internal exception text to the caller.
        raise ImportsProblem(422, "invalid-value", "A field in the record has the wrong type.", uuid=uuid)


# --- endpoints --------------------------------------------------------------


@router.post(
    "/api/import/patches",
    status_code=201,
    summary="Submit one or many create Patches",
    responses={
        201: {"description": "Patch(es) queued. Single submit: the receipt + a Location header. Bulk: one receipt per ndjson line."},
        200: {"description": "A `?preview=true` dry run: what the create would do, written nowhere."},
        400: _PROBLEM_RESPONSE,
        401: _PROBLEM_RESPONSE,
        422: _PROBLEM_RESPONSE,
        501: {**_PROBLEM_RESPONSE, "description": "An edit or move Patch — reserved, not implemented in v1 yet."},
    },
)
async def submit_patches(
    request: Request,
    account: ImportAccountDep,
    preview: Annotated[bool, Query(description="Dry run — validate and show the would-be result, write nothing.")] = False,
) -> Response:
    """Submit create Patches (Book Records) to your account's default Project.

    Each lands in a Batch as `needs_review` for a human to approve; the Courier
    applies it later. This is the general write path — distinct from the legacy
    privileged `POST /api/import`, which is unchanged.
    """
    body = await request.body()
    content_type = request.headers.get("content-type", "")
    # Parsing, validation, the DB write and the preview's add_book.load all block;
    # run them in the threadpool so this async endpoint never stalls the loop.
    return await run_in_threadpool(_submit_sync, body, content_type, account, preview)


def _is_bulk(content_type: str, envelope_count: int) -> bool:
    ndjson = any(token in content_type for token in (NDJSON_MEDIA_TYPE, "ndjson", "jsonl"))
    return ndjson or envelope_count > 1


def _ndjson(records: list[dict], status_code: int) -> Response:
    body = "\n".join(json.dumps(r) for r in records) + "\n"
    return Response(content=body, status_code=status_code, media_type=NDJSON_MEDIA_TYPE)


def _reject_unimplemented_kind(kind: str, uuid: str | None) -> None:
    """Reserved dispatch seams for the other Patch kinds (one endpoint, one dispatch).

    These are intentionally not implemented in P1 — they keep create, edit and move
    on a single endpoint so the later workstreams drop in without refactoring this
    handler.
    """
    if kind == import_patches.KIND_EDIT:
        # TODO(#14750 edits): dispatch to
        # openlibrary.core.edit_submissions.apply_edit_submission(record, comment),
        # landing the edit Patch in needs_review like a create. The apply engine is
        # HTTP-agnostic, so this stays a thin call.
        raise ImportsProblem(501, "not-implemented", "Edit Patches are not available on this endpoint yet (#14750).", uuid=uuid)
    # TODO(#13775 move / P4): formalize Move under the patches API.
    raise ImportsProblem(501, "not-implemented", "Move Patches are not available on this endpoint yet (#13775, P4).", uuid=uuid)


def _submit_sync(body: bytes, content_type: str, account: ImportAccount, preview: bool) -> Response:
    envelopes = _parse_envelopes(body, content_type)
    bulk = _is_bulk(content_type, len(envelopes))

    # Dispatch each envelope by Patch kind, then validate the creates up front: a
    # bad Patch fails the whole submit (no partial writes in v1), naming its `uuid`.
    pairs = []
    for envelope in envelopes:
        record, uuid = _record_and_uuid(envelope)
        if (kind := import_patches.detect_patch_kind(record)) != import_patches.KIND_CREATE:
            _reject_unimplemented_kind(kind, uuid)
        _validate_record(record, uuid)
        pairs.append((record, uuid))

    if preview:
        return _preview(pairs, bulk)

    # One transaction for the whole submit: a mid-loop write failure rolls back
    # every Patch and the freshly-minted Batch, so a submit is all-or-nothing.
    receipts = import_patches.submit_patches(account.username, pairs)

    if bulk:
        return _ndjson(receipts, status_code=201)
    receipt = receipts[0]
    return JSONResponse(
        status_code=201,
        content=receipt,
        headers={"Location": f"/api/import/patches/{receipt['patch_id']}"},
    )


def _preview(pairs: list[tuple[dict, str | None]], bulk: bool) -> Response:
    """Run add_book.load(save=False) per record and report the would-be outcome; write nothing."""
    results = []
    for record, uuid in pairs:
        try:
            results.append(add_book.load(dict(record), save=False))
        except add_book.RequiredFields as e:
            raise ImportsProblem(422, "missing-required-field", str(e), uuid=uuid)
        except Exception:
            # The record already passed validation, so a failure here is on our
            # side: 500, and don't echo the internal exception to the caller.
            logger.exception("preview add_book.load failed")
            raise ImportsProblem(500, "unhandled-exception", "Could not generate a preview for this record.", uuid=uuid)
    if bulk:
        return _ndjson(results, status_code=200)
    return JSONResponse(status_code=200, content=results[0])


@router.get(
    "/api/import/patches/{patch_id}",
    summary="Fetch one Patch",
    response_model=Patch,
    responses={401: _PROBLEM_RESPONSE, 404: _PROBLEM_RESPONSE},
)
def get_patch(patch_id: str, account: ImportAccountDep) -> Patch:
    """Fetch one Patch — its status, outcome and any failure reason."""
    try:
        pid = int(patch_id)
    except ValueError:
        raise ImportsProblem(404, "not-found", f"No Patch {patch_id!r}.")
    patch = import_patches.get_patch(pid)
    # Don't leak another account's Patch to a non-privileged caller — 404, not 403,
    # so a stranger cannot even probe which ids exist.
    if patch is None or (patch.get("submitter") != account.username and not account.is_privileged):
        raise ImportsProblem(404, "not-found", f"No Patch {patch_id!r}.")
    return Patch(**patch)


@router.get(
    "/api/import/patches",
    summary="List your Patches",
    response_model=PatchList,
    responses={401: _PROBLEM_RESPONSE, 403: _PROBLEM_RESPONSE},
)
def list_patches(
    account: ImportAccountDep,
    status: Annotated[str | None, Query(description="Filter by status, e.g. `needs_review`.")] = None,
    uuid: Annotated[str | None, Query(description="Filter by your idempotency key (the Patch `uuid`).")] = None,
    scope: Annotated[str, Query(description="`mine` (default) or `all` (privileged — everyone's Patches).")] = "mine",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PatchList:
    """Query your Patches by status or `uuid`; `?scope=all` widens it for privileged accounts."""
    scope_all = scope == "all"
    if scope_all and not account.is_privileged:
        raise ImportsProblem(403, "forbidden", "`?scope=all` requires a librarian or higher account.")
    total, patches = import_patches.list_patches(account.username, status=status, uuid=uuid, scope_all=scope_all, limit=limit, offset=offset)
    return PatchList(total=total, scope="all" if scope_all else "mine", patches=[Patch(**p) for p in patches])
