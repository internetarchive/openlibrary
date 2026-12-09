"""Tests for the v1 Batches API endpoints (``openlibrary.fastapi.imports.batches``).

These exercise the HTTP contract -- 201 + Location, problem+json (RFC 9457), the
optional create body, GET fetch (404-hides-others) and list (the ``?scope=all``
gate). The service layer's real DB behaviour is covered in
``openlibrary/tests/core/test_import_batches.py``; here the service is mocked so
the tests isolate the endpoint behaviour.
"""

from __future__ import annotations

import pytest

from openlibrary.core.imports.batches import BatchError
from openlibrary.fastapi.imports.patches import ImportAccount, require_import_account


@pytest.fixture
def as_account(fastapi_client):
    """Override auth to run as a given account; clears the override after."""

    def _override(username: str = "bookservice", privileged: bool = False):
        fastapi_client.app.dependency_overrides[require_import_account] = lambda: ImportAccount(username=username, is_privileged=privileged)
        return fastapi_client

    yield _override
    fastapi_client.app.dependency_overrides.pop(require_import_account, None)


@pytest.fixture
def mock_service(monkeypatch):
    """Stub the async service so endpoint tests don't touch the DB."""
    calls: dict = {"create": [], "list": [], "get": []}

    async def fake_create(owner, name=None, project_id=None):
        calls["create"].append({"owner": owner, "name": name, "project_id": project_id})
        if project_id == 999:
            raise BatchError("not-found", f"No Project {project_id} for this account.")
        return {
            "batch_id": 1837,
            "name": name or "batch:generated",
            "project_id": project_id or 1,
            "project": "default",
            "submitter": owner,
            "status": "empty",
            "counts": {},
            "added_time": "2026-12-08T00:00:00",
        }

    async def fake_get(batch_id):
        calls["get"].append(batch_id)
        if batch_id != 1837:
            return None
        return {
            "batch_id": 1837,
            "name": "b1",
            "project_id": 1,
            "project": "default",
            "submitter": "bookservice",
            "status": "needs_review",
            "counts": {"needs_review": 2, "created": 1},
            "added_time": "2026-12-08T00:00:00",
        }

    async def fake_list(owner, status=None, project_id=None, scope_all=False, limit=50, offset=0):
        calls["list"].append({"owner": owner, "status": status, "project_id": project_id, "scope_all": scope_all})
        return 1, [
            {
                "batch_id": 1837,
                "name": "b1",
                "project_id": 1,
                "project": "default",
                "submitter": owner if not scope_all else "someone-else",
                "status": "empty",
                "counts": {},
                "added_time": "2026-12-08T00:00:00",
            }
        ]

    monkeypatch.setattr("openlibrary.core.imports.batches.create_batch", fake_create)
    monkeypatch.setattr("openlibrary.core.imports.batches.get_batch", fake_get)
    monkeypatch.setattr("openlibrary.core.imports.batches.list_batches", fake_list)
    return calls


class TestOpenAPI:
    def test_paths_in_openapi_schema(self, fastapi_client):
        schema = fastapi_client.get("/openapi.json").json()
        assert "/api/import/batches" in schema["paths"]
        assert "/api/import/batches/{batch_id}" in schema["paths"]
        post = schema["paths"]["/api/import/batches"]["post"]
        assert {"201", "401", "404"} <= set(post["responses"])

    def test_docs_render(self, fastapi_client):
        assert fastapi_client.get("/docs").status_code == 200


class TestAuth:
    def test_create_requires_authentication(self, fastapi_client, monkeypatch):
        monkeypatch.setattr("openlibrary.fastapi.imports.patches.get_current_user", lambda: None)
        # No session and no S3 header -> 401 problem+json.
        response = fastapi_client.post("/api/import/batches", json={})
        assert response.status_code == 401
        assert response.headers["content-type"].startswith("application/problem+json")
        assert response.json()["type"].endswith("/not-authenticated")

    def test_list_requires_authentication(self, fastapi_client, monkeypatch):
        monkeypatch.setattr("openlibrary.fastapi.imports.patches.get_current_user", lambda: None)
        response = fastapi_client.get("/api/import/batches")
        assert response.status_code == 401


class TestCreate:
    def test_create_returns_201_location_and_receipt(self, as_account, mock_service):
        client = as_account()
        response = client.post("/api/import/batches", json={"name": "my-batch"})
        assert response.status_code == 201
        receipt = response.json()
        assert receipt["batch_id"] == 1837
        assert receipt["name"] == "my-batch"
        assert receipt["project"] == "default"
        assert receipt["status"] == "empty"
        assert response.headers["location"] == "/api/import/batches/1837"
        assert mock_service["create"][0]["owner"] == "bookservice"

    def test_create_with_empty_body(self, as_account, mock_service):
        client = as_account()
        response = client.post("/api/import/batches", content=b"")
        assert response.status_code == 201
        assert mock_service["create"][0] == {"owner": "bookservice", "name": None, "project_id": None}

    def test_create_passes_project_id(self, as_account, mock_service):
        client = as_account()
        response = client.post("/api/import/batches", json={"project_id": 42})
        assert response.status_code == 201
        assert response.json()["project_id"] == 42
        assert mock_service["create"][0]["project_id"] == 42

    def test_create_unknown_project_is_404_problem(self, as_account, mock_service):
        client = as_account()
        response = client.post("/api/import/batches", json={"project_id": 999})
        assert response.status_code == 404
        assert response.headers["content-type"].startswith("application/problem+json")
        assert response.json()["type"].endswith("/not-found")

    def test_create_non_int_project_id_is_422(self, as_account, mock_service):
        client = as_account()
        response = client.post("/api/import/batches", json={"project_id": "poetry"})
        assert response.status_code == 422
        assert response.json()["type"].endswith("/invalid-value")
        assert mock_service["create"] == []

    def test_create_bool_project_id_is_422(self, as_account, mock_service):
        # JSON true is an int in Python; it must not slip through as project 1.
        client = as_account()
        response = client.post("/api/import/batches", json={"project_id": True})
        assert response.status_code == 422
        assert mock_service["create"] == []

    def test_create_non_object_body_is_400(self, as_account, mock_service):
        client = as_account()
        response = client.post("/api/import/batches", content=b"[1, 2, 3]", headers={"content-type": "application/json"})
        assert response.status_code == 400
        assert response.json()["type"].endswith("/bad-request")
        assert mock_service["create"] == []  # nothing created

    def test_create_non_string_name_is_422(self, as_account, mock_service):
        client = as_account()
        response = client.post("/api/import/batches", json={"name": 5})
        assert response.status_code == 422
        assert response.json()["type"].endswith("/invalid-value")
        assert mock_service["create"] == []

    def test_create_invalid_json_is_400(self, as_account, mock_service):
        client = as_account()
        response = client.post("/api/import/batches", content=b"{not json", headers={"content-type": "application/json"})
        assert response.status_code == 400
        assert mock_service["create"] == []


class TestGet:
    def test_get_own_batch(self, as_account, mock_service):
        client = as_account(username="bookservice")
        response = client.get("/api/import/batches/1837")
        assert response.status_code == 200
        body = response.json()
        assert body["batch_id"] == 1837
        assert body["counts"] == {"needs_review": 2, "created": 1}
        assert body["status"] == "needs_review"

    def test_get_others_batch_is_404_for_non_privileged(self, as_account, mock_service):
        client = as_account(username="someone-who-is-not-the-submitter")
        response = client.get("/api/import/batches/1837")
        assert response.status_code == 404
        assert response.json()["type"].endswith("/not-found")

    def test_get_others_batch_visible_to_privileged(self, as_account, mock_service):
        client = as_account(username="a-librarian", privileged=True)
        response = client.get("/api/import/batches/1837")
        assert response.status_code == 200

    def test_get_missing_is_404(self, as_account, mock_service):
        client = as_account()
        response = client.get("/api/import/batches/999999")
        assert response.status_code == 404

    def test_get_non_integer_id_is_404(self, as_account, mock_service):
        client = as_account()
        response = client.get("/api/import/batches/not-a-number")
        assert response.status_code == 404
        assert response.json()["type"].endswith("/not-found")


class TestList:
    def test_list_defaults_to_mine(self, as_account, mock_service):
        client = as_account()
        response = client.get("/api/import/batches")
        assert response.status_code == 200
        body = response.json()
        assert body["scope"] == "mine"
        assert body["total"] == 1
        assert mock_service["list"][0]["scope_all"] is False

    def test_scope_all_requires_privilege(self, as_account, mock_service):
        client = as_account(privileged=False)
        response = client.get("/api/import/batches?scope=all")
        assert response.status_code == 403
        assert response.json()["type"].endswith("/forbidden")
        assert mock_service["list"] == []  # gate rejects before the service runs

    def test_scope_all_allowed_for_privileged(self, as_account, mock_service):
        client = as_account(privileged=True)
        response = client.get("/api/import/batches?scope=all")
        assert response.status_code == 200
        assert response.json()["scope"] == "all"
        assert mock_service["list"][0]["scope_all"] is True

    def test_status_and_project_filters_pass_through(self, as_account, mock_service):
        client = as_account()
        response = client.get("/api/import/batches?status=needs_review&project_id=42")
        assert response.status_code == 200
        call = mock_service["list"][0]
        assert call["status"] == "needs_review"
        assert call["project_id"] == 42

    def test_non_integer_project_id_filter_is_422(self, as_account, mock_service):
        client = as_account()
        response = client.get("/api/import/batches?project_id=poetry")
        # FastAPI coerces/validates the int query param.
        assert response.status_code == 422
