"""Tests for the v1 Patches API endpoints (``openlibrary.fastapi.imports.patches``).

These exercise the HTTP contract — 201 + Location, problem+json (RFC 9457),
json + ndjson bulk, preview dry-run, GET fetch/list, and the ``?scope=all`` gate.
The service layer's real DB writes are covered in
``openlibrary/tests/core/test_import_patches.py``; here the service is mocked so
the tests isolate the endpoint behaviour.
"""

from __future__ import annotations

import json
import types

import pytest

from openlibrary.fastapi.imports.patches import ImportAccount, require_import_account

VALID_RECORD = {
    "title": "The Wind in the Willows",
    "source_records": ["bookservice:9781234567897"],
    "authors": [{"name": "Kenneth Grahame"}],
    "publishers": ["Methuen"],
    "publish_date": "1908",
}


@pytest.fixture
def as_account(fastapi_client):
    """Override auth to run as a given account; clears the override after."""

    def _override(username: str = "bookservice", privileged: bool = False, alpha: bool = False, import_exempt: bool = False):
        fastapi_client.app.dependency_overrides[require_import_account] = lambda: ImportAccount(
            username=username, is_privileged=privileged, is_alpha=alpha, is_import_exempt=import_exempt
        )
        return fastapi_client

    yield _override
    fastapi_client.app.dependency_overrides.pop(require_import_account, None)


@pytest.fixture
def mock_create(monkeypatch):
    """Stub the service write path so endpoint tests don't touch the DB.

    ``submit_patches`` is the single all-or-nothing write seam (resolve + create in
    one transaction); the fake records one "resolve" per submit and one "create"
    per Patch so the endpoint's partial-write and batch-reuse assertions still hold.
    """
    calls = {"create": [], "resolve": 0}

    async def fake_submit(submitter, patches):
        calls["resolve"] += 1
        receipts = []
        for record, uuid, status in patches:
            calls["create"].append({"record": record, "submitter": submitter, "uuid": uuid, "status": status})
            receipts.append(
                {
                    "patch_id": str(40 + len(calls["create"])),
                    "batch_id": 1837,
                    "status": status,
                    "uuid": uuid or "patch:minted",
                    "project": f"{submitter}-default",
                }
            )
        return receipts

    monkeypatch.setattr("openlibrary.core.imports.patches.submit_patches", fake_submit)
    return calls


class TestOpenAPI:
    """The endpoints self-document via FastAPI (the issue requires /docs to render)."""

    def test_paths_in_openapi_schema(self, fastapi_client):
        schema = fastapi_client.get("/openapi.json").json()
        assert "/api/import/patches" in schema["paths"]
        assert "/api/import/patches/{patch_id}" in schema["paths"]
        post = schema["paths"]["/api/import/patches"]["post"]
        assert {"200", "201", "401", "422"} <= set(post["responses"])

    def test_docs_render(self, fastapi_client):
        assert fastapi_client.get("/docs").status_code == 200


class TestAuth:
    def test_submit_requires_authentication(self, fastapi_client, monkeypatch):
        monkeypatch.setattr("openlibrary.fastapi.imports.patches.get_current_user", lambda: None)
        response = fastapi_client.post("/api/import/patches", json={"patch": VALID_RECORD})
        assert response.status_code == 401
        assert response.headers["content-type"].startswith("application/problem+json")
        body = response.json()
        assert body["type"].endswith("/not-authenticated")
        assert body["status"] == 401


class TestSubmitSingle:
    def test_single_create_returns_201_location_and_receipt(self, as_account, mock_create):
        client = as_account()
        response = client.post("/api/import/patches", json={"uuid": "bookservice:978", "patch": VALID_RECORD})

        assert response.status_code == 201
        receipt = response.json()
        assert receipt["patch_id"] == "41"
        assert receipt["batch_id"] == 1837
        assert receipt["project"] == "bookservice-default"
        assert receipt["status"] == "needs_review"
        assert receipt["uuid"] == "bookservice:978"
        assert response.headers["location"] == "/api/import/patches/41"
        # The submitter is the authenticated account, carried to the Patch.
        assert mock_create["create"][0]["submitter"] == "bookservice"

    def test_missing_patch_key_is_422_problem(self, as_account, mock_create):
        client = as_account()
        response = client.post("/api/import/patches", json={"uuid": "x"})
        assert response.status_code == 422
        assert response.headers["content-type"].startswith("application/problem+json")
        body = response.json()
        assert body["type"].endswith("/missing-required-field")
        assert body["uuid"] == "x"
        assert mock_create["create"] == []  # nothing written

    def test_invalid_record_is_422_problem(self, as_account, mock_create):
        client = as_account()
        bad = {k: v for k, v in VALID_RECORD.items() if k != "publishers"}
        response = client.post("/api/import/patches", json={"patch": bad})
        assert response.status_code == 422
        body = response.json()
        assert body["type"].endswith("/invalid-value")
        assert mock_create["create"] == []

    def test_patch_must_be_object(self, as_account, mock_create):
        client = as_account()
        response = client.post("/api/import/patches", json={"patch": "not-an-object"})
        assert response.status_code == 422
        assert response.json()["type"].endswith("/type-error")


class TestSubmitBulk:
    def test_ndjson_returns_one_receipt_per_line(self, as_account, mock_create):
        client = as_account()
        payload = "\n".join(json.dumps({"uuid": f"u{i}", "patch": VALID_RECORD}) for i in range(3))
        response = client.post(
            "/api/import/patches",
            content=payload,
            headers={"content-type": "application/x-ndjson"},
        )
        assert response.status_code == 201
        assert response.headers["content-type"].startswith("application/x-ndjson")
        lines = [line for line in response.text.splitlines() if line.strip()]
        assert len(lines) == 3
        receipts = [json.loads(line) for line in lines]
        assert [r["uuid"] for r in receipts] == ["u0", "u1", "u2"]
        assert all(r["status"] == "needs_review" for r in receipts)
        # All three Patches share one Batch (one submit -> one Batch).
        assert mock_create["resolve"] == 1
        assert {r["batch_id"] for r in receipts} == {1837}

    def test_ndjson_bad_line_fails_whole_submit(self, as_account, mock_create):
        client = as_account()
        payload = json.dumps({"uuid": "ok", "patch": VALID_RECORD}) + "\n{not json}"
        response = client.post(
            "/api/import/patches",
            content=payload,
            headers={"content-type": "application/x-ndjson"},
        )
        assert response.status_code == 400
        assert response.json()["type"].endswith("/bad-request")
        assert mock_create["create"] == []

    def test_ndjson_invalid_record_names_its_uuid(self, as_account, mock_create):
        client = as_account()
        bad = {k: v for k, v in VALID_RECORD.items() if k != "publishers"}
        payload = "\n".join([json.dumps({"uuid": "good", "patch": VALID_RECORD}), json.dumps({"uuid": "bad", "patch": bad})])
        response = client.post(
            "/api/import/patches",
            content=payload,
            headers={"content-type": "application/x-ndjson"},
        )
        assert response.status_code == 422
        assert response.json()["uuid"] == "bad"
        assert mock_create["create"] == []  # all-or-nothing

    def test_empty_json_array_is_400_and_mints_no_batch(self, as_account, mock_create):
        # An empty `[]` body must 400 up front, never mint a Batch then crash on receipts[0].
        client = as_account()
        response = client.post("/api/import/patches", json=[])
        assert response.status_code == 400
        assert response.json()["type"].endswith("/bad-request")
        assert mock_create["resolve"] == 0  # no Batch minted on empty
        assert mock_create["create"] == []

    def test_empty_json_array_preview_is_400(self, as_account, mock_create):
        client = as_account()
        response = client.post("/api/import/patches?preview=true", json=[])
        assert response.status_code == 400
        assert response.json()["type"].endswith("/bad-request")


class TestPreview:
    def test_preview_runs_add_book_without_saving(self, as_account, mock_create, monkeypatch):
        client = as_account()
        preview_result = {"success": True, "edition": {"key": "/books/OL1M", "status": "created"}}
        monkeypatch.setattr(
            "openlibrary.fastapi.imports.patches.add_book.load",
            lambda rec, save=True: preview_result,
        )
        response = client.post("/api/import/patches?preview=true", json={"patch": VALID_RECORD})
        assert response.status_code == 200
        assert response.json() == preview_result
        # A dry run writes nothing.
        assert mock_create["create"] == []
        assert mock_create["resolve"] == 0

    def test_preview_passes_save_false(self, as_account, mock_create, monkeypatch):
        client = as_account()
        captured = {}

        def fake_load(rec, save=True):
            captured["save"] = save
            return {"success": True}

        monkeypatch.setattr("openlibrary.fastapi.imports.patches.add_book.load", fake_load)
        client.post("/api/import/patches?preview=true", json={"patch": VALID_RECORD})
        assert captured["save"] is False

    def test_preview_edit_reports_outcome_without_writing(self, as_account, mock_create, monkeypatch):
        client = as_account(alpha=True)
        monkeypatch.setattr(
            "openlibrary.fastapi.imports.patches.edit_submissions.preview_edit_submission",
            lambda record: types.SimpleNamespace(outcome="applied", message="applied 1 op(s)", key="/works/OL1W"),
        )
        edit = {"work": "/works/OL1W", "based_on": 3, "set": {"title": "x"}}
        response = client.post("/api/import/patches?preview=true", json={"patch": edit})
        assert response.status_code == 200
        body = response.json()
        assert body["op"] == "edit"
        assert body["key"] == "/works/OL1W"
        assert body["outcome"] == "applied"
        # A dry run writes nothing.
        assert mock_create["create"] == []
        assert mock_create["resolve"] == 0


class TestFetch:
    def test_fetch_returns_patch(self, as_account, monkeypatch):
        client = as_account()

        async def fake_get(pid):
            return {
                "patch_id": str(pid),
                "batch_id": 1837,
                "status": "needs_review",
                "uuid": "u1",
                "submitter": "bookservice",
                "project": "bookservice-default",
            }

        monkeypatch.setattr("openlibrary.core.imports.patches.get_patch", fake_get)
        response = client.get("/api/import/patches/41")
        assert response.status_code == 200
        assert response.json()["patch_id"] == "41"

    def test_fetch_missing_is_404_problem(self, as_account, monkeypatch):
        client = as_account()

        async def fake_get(pid):
            return None

        monkeypatch.setattr("openlibrary.core.imports.patches.get_patch", fake_get)
        response = client.get("/api/import/patches/999")
        assert response.status_code == 404
        assert response.json()["type"].endswith("/not-found")

    def test_fetch_other_owner_is_404_for_non_privileged(self, as_account, monkeypatch):
        client = as_account(username="alice", privileged=False)

        async def fake_get(pid):
            return {"patch_id": str(pid), "batch_id": 1, "status": "needs_review", "uuid": "u", "submitter": "bob"}

        monkeypatch.setattr("openlibrary.core.imports.patches.get_patch", fake_get)
        response = client.get("/api/import/patches/5")
        assert response.status_code == 404

    def test_fetch_other_owner_allowed_for_privileged(self, as_account, monkeypatch):
        client = as_account(username="alice", privileged=True)

        async def fake_get(pid):
            return {"patch_id": str(pid), "batch_id": 1, "status": "needs_review", "uuid": "u", "submitter": "bob"}

        monkeypatch.setattr("openlibrary.core.imports.patches.get_patch", fake_get)
        response = client.get("/api/import/patches/5")
        assert response.status_code == 200

    def test_fetch_non_integer_is_404(self, as_account):
        client = as_account()
        response = client.get("/api/import/patches/not-a-number")
        assert response.status_code == 404


class TestPatchKindDispatch:
    """create and edit work; move is a reserved 501 seam (one endpoint, one dispatch)."""

    def test_valid_edit_patch_queues_needs_review(self, as_account, mock_create):
        # A well-formed edit IR validates up front and is queued like a create
        # (needs_review); the Courier applies it later.
        client = as_account(alpha=True)
        edit = {"work": "/works/OL1W", "based_on": 3, "set": {"title": "x"}}
        response = client.post("/api/import/patches", json={"uuid": "e1", "patch": edit})
        assert response.status_code == 201
        assert response.json()["status"] == "needs_review"
        assert mock_create["create"][0]["record"] == edit
        assert mock_create["create"][0]["uuid"] == "e1"

    def test_invalid_edit_patch_is_422_zero_writes(self, as_account, mock_create):
        # `set` without `based_on` is an invalid edit -> rejected up front, nothing written.
        client = as_account(alpha=True)
        response = client.post("/api/import/patches", json={"uuid": "e2", "patch": {"work": "/works/OL1W", "set": {"title": "x"}}})
        assert response.status_code == 422
        body = response.json()
        assert body["type"].endswith("/edit-invalid")
        assert body["uuid"] == "e2"
        assert mock_create["create"] == []

    def test_object_array_edit_is_rejected_up_front(self, as_account, mock_create):
        # The shipped guard (Guillermo #4) surfaces as a 422 at the endpoint.
        client = as_account(alpha=True)
        edit = {"edition": "/books/OL1M", "add": {"languages": [{"key": "/languages/eng"}]}}
        response = client.post("/api/import/patches", json={"patch": edit})
        assert response.status_code == 422
        assert "identity" in response.json()["detail"]
        assert mock_create["create"] == []

    def test_move_patch_is_501(self, as_account, mock_create):
        client = as_account()
        response = client.post("/api/import/patches", json={"patch": {"op": "move", "from": "/works/OL1W"}})
        assert response.status_code == 501
        assert response.json()["type"].endswith("/not-implemented")
        assert mock_create["create"] == []

    def test_create_still_works_alongside_dispatch(self, as_account, mock_create):
        client = as_account()
        response = client.post("/api/import/patches", json={"patch": VALID_RECORD})
        assert response.status_code == 201

    def test_mixed_bulk_with_an_invalid_edit_fails_whole_submit(self, as_account, mock_create):
        # A valid create + an invalid edit (set without based_on) -> whole submit 422, zero writes.
        client = as_account(alpha=True)
        bad_edit = {"work": "/works/OL1W", "set": {"title": "x"}}
        payload = "\n".join([json.dumps({"uuid": "ok", "patch": VALID_RECORD}), json.dumps({"uuid": "e", "patch": bad_edit})])
        response = client.post("/api/import/patches", content=payload, headers={"content-type": "application/x-ndjson"})
        assert response.status_code == 422
        assert response.json()["uuid"] == "e"
        assert mock_create["create"] == []


class TestPermissionPolicy:
    """The one policy spot, enforced at submit: alpha access gate + per-kind review status."""

    def test_delete_from_non_alpha_is_403(self, as_account, mock_create):
        client = as_account(alpha=False)
        response = client.post("/api/import/patches", json={"patch": {"op": "delete", "keys": ["/works/OL1W"]}})
        assert response.status_code == 403
        assert response.json()["type"].endswith("/forbidden")
        assert mock_create["create"] == []

    def test_typed_create_from_non_alpha_is_403(self, as_account, mock_create):
        client = as_account(alpha=False)
        patch = {"type": {"key": "/type/author"}, "name": "Kenneth Grahame"}
        response = client.post("/api/import/patches", json={"patch": patch})
        assert response.status_code == 403
        assert mock_create["create"] == []

    def test_delete_from_alpha_queues_needs_review(self, as_account, mock_create):
        client = as_account(alpha=True)
        response = client.post("/api/import/patches", json={"uuid": "d1", "patch": {"op": "delete", "keys": ["/works/OL1W"]}})
        assert response.status_code == 201
        assert response.json()["status"] == "needs_review"
        assert mock_create["create"][0]["status"] == "needs_review"

    def test_typed_create_from_alpha_queues_needs_review(self, as_account, mock_create):
        client = as_account(alpha=True)
        patch = {"type": {"key": "/type/work"}, "title": "The Wind in the Willows"}
        response = client.post("/api/import/patches", json={"patch": patch})
        assert response.status_code == 201
        assert response.json()["status"] == "needs_review"

    def test_invalid_typed_create_is_422(self, as_account, mock_create):
        client = as_account(alpha=True)
        patch = {"type": {"key": "/type/edition"}, "title": "T"}  # missing works
        response = client.post("/api/import/patches", json={"patch": patch})
        assert response.status_code == 422
        assert response.json()["type"].endswith("/create-typed-invalid")
        assert mock_create["create"] == []

    def test_exempt_account_create_skips_review(self, as_account, mock_create):
        client = as_account(import_exempt=True)
        response = client.post("/api/import/patches", json={"patch": VALID_RECORD})
        assert response.status_code == 201
        assert response.json()["status"] == "pending"

    def test_non_exempt_create_is_held_for_review(self, as_account, mock_create):
        client = as_account(import_exempt=False)
        response = client.post("/api/import/patches", json={"patch": VALID_RECORD})
        assert response.json()["status"] == "needs_review"

    def test_delete_is_never_exempt_from_review(self, as_account, mock_create):
        # Even an import-exempt alpha account's delete is held for review.
        client = as_account(alpha=True, import_exempt=True)
        response = client.post("/api/import/patches", json={"patch": {"op": "delete", "keys": ["/works/OL1W"]}})
        assert response.status_code == 201
        assert response.json()["status"] == "needs_review"


TYPED_PATCH = {
    "op": "create",
    "type": {"key": "/type/work"},
    "title": "The Wind in the Willows",
    "authors": [{"type": {"key": "/type/author"}, "name": "Kenneth Grahame"}],
    "editions": [{"type": {"key": "/type/edition"}, "title": "The Wind in the Willows", "publishers": ["Methuen"], "source_records": ["bwb:9781234567897"]}],
}


class TestCreateTyped:
    """A typed create: a typed OL record tree. Alpha-gated, always needs_review, told apart by root type."""

    def test_from_non_alpha_is_403(self, as_account, mock_create):
        client = as_account(alpha=False)
        response = client.post("/api/import/patches", json={"patch": TYPED_PATCH})
        assert response.status_code == 403
        assert response.json()["type"].endswith("/forbidden")
        assert mock_create["create"] == []

    def test_from_alpha_queues_needs_review(self, as_account, mock_create):
        client = as_account(alpha=True)
        response = client.post("/api/import/patches", json={"uuid": "t1", "patch": TYPED_PATCH})
        assert response.status_code == 201
        assert response.json()["status"] == "needs_review"
        assert mock_create["create"][0]["record"] == TYPED_PATCH
        assert mock_create["create"][0]["uuid"] == "t1"

    def test_is_never_exempt_from_review(self, as_account, mock_create):
        client = as_account(alpha=True, import_exempt=True)
        response = client.post("/api/import/patches", json={"patch": TYPED_PATCH})
        assert response.status_code == 201
        assert response.json()["status"] == "needs_review"

    def test_edition_without_works_is_422(self, as_account, mock_create):
        client = as_account(alpha=True)
        response = client.post("/api/import/patches", json={"patch": {"type": {"key": "/type/edition"}, "title": "T"}})
        assert response.status_code == 422
        assert response.json()["type"].endswith("/create-typed-invalid")
        assert mock_create["create"] == []

    def test_edition_node_carrying_authors_is_422(self, as_account, mock_create):
        # OL's data model: authorship is on the work; an edition node's `authors` is rejected up front.
        client = as_account(alpha=True)
        patch = {
            "type": {"key": "/type/work"},
            "title": "T",
            "editions": [{"type": {"key": "/type/edition"}, "title": "T", "authors": [{"name": "X"}]}],
        }
        response = client.post("/api/import/patches", json={"patch": patch})
        assert response.status_code == 422
        assert response.json()["type"].endswith("/create-typed-invalid")
        assert mock_create["create"] == []

    def test_preview_returns_the_receipt_without_writing(self, as_account, mock_create, monkeypatch):
        client = as_account(alpha=True)
        plan = {"root": "/works/__new__1", "created": [{"type": "/type/work", "key": "/works/__new__1"}], "modified": [], "matched": [], "referenced": []}
        fake = types.SimpleNamespace(success=True, message=None, receipt=lambda: plan)
        monkeypatch.setattr("openlibrary.fastapi.imports.patches.typed_creates.apply_typed_create", lambda record, save=True: fake)
        response = client.post("/api/import/patches?preview=true", json={"patch": TYPED_PATCH})
        assert response.status_code == 200
        body = response.json()
        assert body["op"] == "create"
        assert body["outcome"] == "ready"
        assert body["receipt"] == plan
        assert mock_create["create"] == []

    def test_bulk_mixing_typed_create_and_book_record(self, as_account, mock_create):
        client = as_account(alpha=True)
        payload = "\n".join([json.dumps({"uuid": "typed", "patch": TYPED_PATCH}), json.dumps({"uuid": "book", "patch": VALID_RECORD})])
        response = client.post("/api/import/patches", content=payload, headers={"content-type": "application/x-ndjson"})
        assert response.status_code == 201
        assert len(mock_create["create"]) == 2
        assert {p["uuid"] for p in mock_create["create"]} == {"typed", "book"}


class TestErrorsAreProblemJson:
    """Regression: every failure is problem+json, never a bare 500 (reviewer MAJOR + minors)."""

    def test_wrong_typed_field_is_422_not_500(self, as_account, mock_create):
        # source_records=[123] trips a validator's `.split(":")` with AttributeError,
        # which pydantic does NOT wrap in ValidationError — must still be 422 problem+json.
        client = as_account()
        bad = {**VALID_RECORD, "source_records": [123]}
        response = client.post("/api/import/patches", json={"patch": bad})
        assert response.status_code == 422
        assert response.headers["content-type"].startswith("application/problem+json")
        assert response.json()["type"].endswith("/invalid-value")
        assert mock_create["create"] == []

    def test_non_list_source_records_is_422(self, as_account, mock_create):
        client = as_account()
        bad = {**VALID_RECORD, "source_records": 123}
        response = client.post("/api/import/patches", json={"patch": bad})
        assert response.status_code == 422
        assert response.headers["content-type"].startswith("application/problem+json")

    def test_bulk_bad_uuid_shape_is_422_not_500(self, as_account, mock_create):
        # Reviewer reproducer: line1 valid uuid, line2 a non-string uuid. The bad
        # `uuid` must be caught up front as 422 problem+json — never slip past
        # validation and explode at write time as a bare 500 with a partial write.
        client = as_account()
        payload = "\n".join(
            [
                json.dumps({"uuid": "good", "patch": VALID_RECORD}),
                json.dumps({"uuid": {"bad": "shape"}, "patch": VALID_RECORD}),
            ]
        )
        response = client.post("/api/import/patches", content=payload, headers={"content-type": "application/x-ndjson"})
        assert response.status_code == 422
        assert response.headers["content-type"].startswith("application/problem+json")
        assert response.json()["type"].endswith("/invalid-uuid")
        # Fails before any write — all-or-nothing, and before resolve_batch.
        assert mock_create["create"] == []
        assert mock_create["resolve"] == 0

    def test_single_non_string_uuid_is_422(self, as_account, mock_create):
        client = as_account()
        response = client.post("/api/import/patches", json={"uuid": 12345, "patch": VALID_RECORD})
        assert response.status_code == 422
        assert response.json()["type"].endswith("/invalid-uuid")
        assert mock_create["create"] == []

    def test_empty_uuid_is_422(self, as_account, mock_create):
        client = as_account()
        response = client.post("/api/import/patches", json={"uuid": "   ", "patch": VALID_RECORD})
        assert response.status_code == 422
        assert response.json()["type"].endswith("/invalid-uuid")
        assert mock_create["create"] == []

    def test_non_utf8_body_is_400(self, as_account, mock_create):
        client = as_account()
        response = client.post(
            "/api/import/patches",
            content=b"\xff\xfe not utf-8",
            headers={"content-type": "application/json"},
        )
        assert response.status_code == 400
        assert response.headers["content-type"].startswith("application/problem+json")
        assert response.json()["type"].endswith("/bad-request")

    def test_preview_unexpected_error_is_500_without_leaking_internals(self, as_account, mock_create, monkeypatch):
        client = as_account()

        def boom(rec, save=True):
            raise RuntimeError("secret internal detail")

        monkeypatch.setattr("openlibrary.fastapi.imports.patches.add_book.load", boom)
        response = client.post("/api/import/patches?preview=true", json={"patch": VALID_RECORD})
        assert response.status_code == 500
        assert response.headers["content-type"].startswith("application/problem+json")
        body = response.json()
        assert body["type"].endswith("/unhandled-exception")
        # The internal exception text must not reach the client.
        assert "secret internal detail" not in json.dumps(body)

    def test_s3_auth_transport_error_is_503(self, fastapi_client, monkeypatch):
        monkeypatch.setattr("openlibrary.fastapi.imports.patches.get_current_user", lambda: None)

        def unreachable(access, secret):
            raise ConnectionError("auth service down")

        monkeypatch.setattr(
            "openlibrary.accounts.model.InternetArchiveAccount.s3auth",
            staticmethod(unreachable),
        )
        response = fastapi_client.post(
            "/api/import/patches",
            json={"patch": VALID_RECORD},
            headers={"authorization": "LOW abc:def"},
        )
        assert response.status_code == 503
        assert response.headers["content-type"].startswith("application/problem+json")
        assert response.json()["type"].endswith("/service-unavailable")


class TestList:
    def test_list_scopes_to_caller(self, as_account, monkeypatch):
        client = as_account(username="bookservice")
        captured = {}

        async def fake_list(submitter, status=None, uuid=None, scope_all=False, limit=50, offset=0):
            captured.update(submitter=submitter, scope_all=scope_all, status=status)
            return 2, [
                {"patch_id": "1", "batch_id": 1, "status": "needs_review", "uuid": "a"},
                {"patch_id": "2", "batch_id": 1, "status": "needs_review", "uuid": "b"},
            ]

        monkeypatch.setattr("openlibrary.core.imports.patches.list_patches", fake_list)
        response = client.get("/api/import/patches")
        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 2
        assert body["scope"] == "mine"
        assert len(body["patches"]) == 2
        assert captured["submitter"] == "bookservice"
        assert captured["scope_all"] is False

    def test_scope_all_requires_privilege(self, as_account, monkeypatch):
        client = as_account(privileged=False)

        async def fake_list(*a, **k):
            return 0, []

        monkeypatch.setattr("openlibrary.core.imports.patches.list_patches", fake_list)
        response = client.get("/api/import/patches?scope=all")
        assert response.status_code == 403
        assert response.json()["type"].endswith("/forbidden")

    def test_scope_all_allowed_for_privileged(self, as_account, monkeypatch):
        client = as_account(privileged=True)
        captured = {}

        async def fake_list(submitter, status=None, uuid=None, scope_all=False, limit=50, offset=0):
            captured["scope_all"] = scope_all
            return 0, []

        monkeypatch.setattr("openlibrary.core.imports.patches.list_patches", fake_list)
        response = client.get("/api/import/patches?scope=all")
        assert response.status_code == 200
        assert response.json()["scope"] == "all"
        assert captured["scope_all"] is True

    def test_status_and_uuid_filters_passed_through(self, as_account, monkeypatch):
        client = as_account()
        captured = {}

        async def fake_list(submitter, status=None, uuid=None, scope_all=False, limit=50, offset=0):
            captured.update(status=status, uuid=uuid)
            return 0, []

        monkeypatch.setattr("openlibrary.core.imports.patches.list_patches", fake_list)
        client.get("/api/import/patches?status=needs_review&uuid=bookservice:978")
        assert captured["status"] == "needs_review"
        assert captured["uuid"] == "bookservice:978"
