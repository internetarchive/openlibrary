"""FastAPI endpoints for the v1 Imports *Patches* API.

``POST /api/import/patches`` is the general, review-by-default write path: any
authenticated account (archive.org S3 keys *or* a logged-in session) submits one
Patch as ``application/json`` or many as ``application/x-ndjson``; each carries a
create (a Book Record) or an edit (a value-based change to an existing record,
#14750) and lands in a Batch as ``needs_review`` for a human to approve. A
submit returns ``201 Created`` with a ``Location`` to poll (receipt per line for
a bulk submit); ``?preview=true`` makes it a dry run that writes nothing.
``GET /api/import/patches/{patch_id}`` fetches one; ``GET /api/import/patches``
lists your Patches (``?scope=all`` widens it for privileged accounts). Errors are
``problem+json`` (RFC 9457).

The legacy privileged ``POST /api/import`` (``can_write`` queue-skip, straight to
the Catalog) is unchanged and lives in ``plugins/importapi/code.py``.

Contract: the Imports developer portal (``/developers/imports``) and epic #13775.
Service/routing logic is in :mod:`openlibrary.core.imports.patches`.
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
from openlibrary.core.imports import deletions, edit_submissions, raw_creates, relational_creates
from openlibrary.core.imports import patches as import_patches
from openlibrary.core.imports import policy as import_policy
from openlibrary.fastapi.imports.errors import _PROBLEM_RESPONSE, ImportsProblem, not_found, scope_all_forbidden
from openlibrary.plugins.importapi.import_validator import import_validator
from openlibrary.utils.request_context import site

logger = logging.getLogger("openlibrary.import_patches")

router = APIRouter(tags=["import"])

NDJSON_MEDIA_TYPE = "application/x-ndjson"

#: Upper bound on a Patch `uuid` (the client's idempotency key, stored as `ia_id`).
#: Generous enough for a URL or a prefixed id, bounded so a bad key can't bloat a row.
_MAX_UUID_LEN = 255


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


# --- auth -------------------------------------------------------------------


class ImportAccount(BaseModel):
    """The authenticated submitter and the capabilities the patch policy reads.

    ``is_privileged`` gates ``?scope=all``; ``is_alpha`` and ``is_import_exempt``
    feed :mod:`openlibrary.core.imports.policy` (the access gate and the
    review-exemption for creates).
    """

    username: str
    is_privileged: bool
    is_alpha: bool = False
    is_import_exempt: bool = False


def _import_exempt(user_key: str) -> bool:
    """Whether ``user_key`` is exempt from create review — the existing can_write system (unchanged)."""
    from openlibrary.plugins.openlibrary.code import _get_bots, _get_members_of_group  # noqa: PLC0415

    exempt = _get_members_of_group("/usergroup/api") + _get_members_of_group("/usergroup/admin") + _get_bots()
    return user_key in exempt


def _caps_for(username: str) -> dict:
    """Resolve the submitter's policy capabilities from their account doc."""
    try:
        user = site.get().get(f"/people/{username}")
    except Exception:  # noqa: BLE001
        user = None
    if not user:
        return {"is_privileged": False, "is_alpha": False, "is_import_exempt": False}
    return {
        "is_privileged": bool(user.is_librarian_or_higher()),
        "is_alpha": bool(user.is_usergroup_member(import_policy.ALPHA_USERGROUP)),
        "is_import_exempt": _import_exempt(user.key),
    }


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
    return ImportAccount(username=ol_account.username, **_caps_for(ol_account.username))


def require_import_account(request: Request) -> ImportAccount:
    """Authenticate the submitter: a logged-in session, or archive.org S3 keys.

    A plain ``def`` so FastAPI runs it in the threadpool — ``get_current_user``
    and the S3 auth call both block. No new auth scheme: this is the settled v1
    pair (S3 keys + login).
    """
    if user := get_current_user():
        username = user.key.removeprefix("/people/")
        return ImportAccount(
            username=username,
            is_privileged=bool(user.is_librarian_or_higher()),
            is_alpha=bool(user.is_usergroup_member(import_policy.ALPHA_USERGROUP)),
            is_import_exempt=_import_exempt(user.key),
        )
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
        if not parsed:
            raise ImportsProblem(400, "bad-request", "A submit must carry at least one Patch.")
        return parsed
    return [parsed]


def _check_uuid(uuid: Any) -> str | None:
    """Validate an envelope's optional ``uuid`` (idempotency key) as a bounded non-empty string, before any write."""
    if uuid is None:
        return None
    if not isinstance(uuid, str) or not uuid.strip() or len(uuid) > _MAX_UUID_LEN:
        # An invalid key is not echoed back as the problem's `uuid` (a non-string would break the schema).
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
    """Validate a Book Record like the create path does, mapping every rejection to a 422 problem+json."""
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
        # A wrong-typed field trips a validator before schema checks; pydantic doesn't wrap that in ValidationError.
        raise ImportsProblem(422, "invalid-value", "A field in the record has the wrong type.", uuid=uuid)


# --- endpoints --------------------------------------------------------------


@router.post(
    "/api/import/patches",
    status_code=201,
    summary="Submit one or many Patches (create or edit)",
    responses={
        201: {"description": "Patch(es) queued. Single submit: the receipt + a Location header. Bulk: one receipt per ndjson line."},
        200: {"description": "A `?preview=true` dry run: what the create/edit would do, written nowhere."},
        400: _PROBLEM_RESPONSE,
        401: _PROBLEM_RESPONSE,
        422: _PROBLEM_RESPONSE,
        501: {**_PROBLEM_RESPONSE, "description": "A move Patch — reserved, not implemented in v1 yet."},
    },
)
async def submit_patches(
    request: Request,
    account: ImportAccountDep,
    preview: Annotated[bool, Query(description="Dry run — validate and show the would-be result, write nothing.")] = False,
) -> Response:
    """Submit Patches to your account's default Project — a create (a Book Record)
    or an edit (a value-based change to an existing work/edition/author; see #14750).

    Each lands in a Batch as `needs_review` for a human to approve; the Courier
    applies it later. This is the general write path — distinct from the legacy
    privileged `POST /api/import`, which is unchanged.
    """
    body = await request.body()
    content_type = request.headers.get("content-type", "")
    envelopes = _parse_envelopes(body, content_type)
    bulk = _is_bulk(content_type, len(envelopes))
    # Up-front per-kind validation and the policy gate are sync/CPU; keep them off the loop.
    patches = await run_in_threadpool(_validate_submission, envelopes, account)

    if preview:
        # add_book.load hits the DB and blocks; keep the dry run off the loop too.
        return await run_in_threadpool(_preview, patches, bulk)

    # submit_patches resolves the Batch and writes every Patch in one transaction: all-or-nothing.
    receipts = await import_patches.submit_patches(account.username, patches)
    if bulk:
        return _ndjson(receipts, status_code=201)
    receipt = receipts[0]
    return JSONResponse(
        status_code=201,
        content=receipt,
        headers={"Location": f"/api/import/patches/{receipt['patch_id']}"},
    )


def _is_bulk(content_type: str, envelope_count: int) -> bool:
    ndjson = any(token in content_type for token in (NDJSON_MEDIA_TYPE, "ndjson", "jsonl"))
    return ndjson or envelope_count > 1


def _ndjson(records: list[dict], status_code: int) -> Response:
    body = "\n".join(json.dumps(r) for r in records) + "\n"
    return Response(content=body, status_code=status_code, media_type=NDJSON_MEDIA_TYPE)


def _reject_unimplemented_kind(kind: str, uuid: str | None) -> None:
    """501 for Move: create and edit are implemented, Move is a reserved P4 seam."""
    # TODO(#13775 move / P4): formalize Move under the patches API.
    raise ImportsProblem(501, "not-implemented", "Move Patches are not available on this endpoint yet (#13775, P4).", uuid=uuid)


def _validate_edit(record: dict, uuid: str | None) -> None:
    """Reject a malformed edit IR with a 422 before any write (as creates are gated).

    So a bad edit in a bulk submit fails the whole submit with zero writes. The
    precondition/conflict checks run later, when the Courier applies the queued Patch.
    """
    if errors := edit_submissions.validate_edit_submission(record):
        raise ImportsProblem(422, "edit-invalid", "; ".join(errors), uuid=uuid)


def _validate_delete(record: dict, uuid: str | None) -> None:
    """Reject a malformed delete Patch with a 422 before any write."""
    if errors := deletions.validate_delete(record):
        raise ImportsProblem(422, "delete-invalid", "; ".join(errors), uuid=uuid)


def _validate_create_raw(record: dict, uuid: str | None) -> None:
    """Reject a malformed create-raw Patch with a 422 before any write."""
    if errors := raw_creates.validate_create_raw(record):
        raise ImportsProblem(422, "create-raw-invalid", "; ".join(errors), uuid=uuid)


def _validate_create_relational(record: dict, uuid: str | None) -> None:
    """Reject a malformed create-relational Patch with a 422 before any write."""
    if errors := relational_creates.validate_create_relational(record):
        raise ImportsProblem(422, "create-relational-invalid", "; ".join(errors), uuid=uuid)


#: Submit-time validator per kind. Move has none (it 501s before this map).
_VALIDATORS = {
    import_patches.KIND_EDIT: _validate_edit,
    import_patches.KIND_DELETE: _validate_delete,
    import_patches.KIND_CREATE_RAW: _validate_create_raw,
    import_patches.KIND_CREATE_RELATIONAL: _validate_create_relational,
    import_patches.KIND_CREATE: _validate_record,
}


def _validate_submission(envelopes: list[dict], account: ImportAccount) -> list[tuple[dict, str | None, str]]:
    """Validate and policy-gate every Patch up front; one bad or forbidden Patch fails the whole submit.

    For each envelope: detect the kind, enforce the access gate (alpha kinds need
    an ``ImportsAPIalpha`` account), validate the kind's body, and resolve the
    landing status the policy dictates. Returns ``(record, uuid, status)`` triples.
    """
    patches = []
    for envelope in envelopes:
        record, uuid = _record_and_uuid(envelope)
        kind = import_patches.detect_patch_kind(record)
        if kind == import_patches.KIND_MOVE:
            _reject_unimplemented_kind(kind, uuid)
        if not import_policy.may_submit(kind, account):
            raise ImportsProblem(403, "forbidden", f"The `{kind}` patch kind is limited to ImportsAPIalpha members.", uuid=uuid)
        _VALIDATORS[kind](record, uuid)
        patches.append((record, uuid, import_policy.submit_status(kind, account)))
    return patches


def _preview_edit(record: dict) -> dict:
    """Dry-run an edit against the live record and return the would-be outcome.

    Writes nothing; the outcome (applied/conflict/missing/invalid) is informative,
    not an error.
    """
    result = edit_submissions.preview_edit_submission(record)
    return {
        "op": import_patches.KIND_EDIT,
        "key": edit_submissions.edit_target_key(record),
        "status": "preview",
        "outcome": str(result.outcome),
        "message": result.message,
    }


def _preview_delete(record: dict) -> dict:
    """Dry-run a delete: report whether the targeted records exist. Writes nothing."""
    keys = deletions.delete_keys(record)
    missing = [key for key in keys if site.get().get(key) is None]
    return {
        "op": import_patches.KIND_DELETE,
        "keys": keys,
        "status": "preview",
        "outcome": "missing" if missing else "ready",
        "message": f"no record at {', '.join(missing)}" if missing else f"would delete {len(keys)} record(s)",
    }


def _preview_create_raw(record: dict) -> dict:
    """Dry-run a create-raw: report the entity that would be created. Writes nothing."""
    return {
        "op": import_patches.KIND_CREATE_RAW,
        "entity": record.get("entity"),
        "status": "preview",
        "outcome": "ready",
        "message": f"would create a new {record.get('entity')}",
    }


def _preview_create_relational(record: dict) -> dict:
    """Dry-run a create-relational: report the linked records that would be created. Writes nothing."""
    authors = len(record.get("authors", []))
    editions = len(record.get("editions", []))
    return {
        "op": import_patches.KIND_CREATE_RELATIONAL,
        "status": "preview",
        "outcome": "ready",
        "message": f"would create a new work with {authors} author(s) and {editions} edition(s)",
    }


def _preview(patches: list[tuple[dict, str | None, str]], bulk: bool) -> Response:
    """Dry-run each Patch (create via add_book.load, others via their planner); write nothing."""
    results = []
    for record, uuid, _status in patches:
        kind = import_patches.detect_patch_kind(record)
        if kind == import_patches.KIND_EDIT:
            results.append(_preview_edit(record))
            continue
        if kind == import_patches.KIND_DELETE:
            results.append(_preview_delete(record))
            continue
        if kind == import_patches.KIND_CREATE_RAW:
            results.append(_preview_create_raw(record))
            continue
        if kind == import_patches.KIND_CREATE_RELATIONAL:
            results.append(_preview_create_relational(record))
            continue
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
async def get_patch(patch_id: str, account: ImportAccountDep) -> Patch:
    """Fetch one Patch — its status, outcome and any failure reason."""
    try:
        pid = int(patch_id)
    except ValueError:
        raise not_found("Patch", patch_id)
    patch = await import_patches.get_patch(pid)
    # Don't leak another account's Patch to a non-privileged caller — 404, not 403,
    # so a stranger cannot even probe which ids exist.
    if patch is None or (patch.get("submitter") != account.username and not account.is_privileged):
        raise not_found("Patch", patch_id)
    return Patch(**patch)


@router.get(
    "/api/import/patches",
    summary="List your Patches",
    response_model=PatchList,
    responses={401: _PROBLEM_RESPONSE, 403: _PROBLEM_RESPONSE},
)
async def list_patches(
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
        raise scope_all_forbidden()
    total, patches = await import_patches.list_patches(account.username, status=status, uuid=uuid, scope_all=scope_all, limit=limit, offset=offset)
    return PatchList(total=total, scope="all" if scope_all else "mine", patches=[Patch(**p) for p in patches])
