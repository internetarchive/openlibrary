"""Tests for the v1 Projects API endpoint (``openlibrary.fastapi.imports.projects``).

Exercise the HTTP contract of ``PUT /api/import/projects/{project_id}`` -- the
owner/librarian authorisation split, the 404 that hides others' Projects, the
empty-body 400, and the duplicate-name 409. The async model is mocked so the
tests isolate endpoint behaviour; the model's real DB writes are covered in
``openlibrary/tests/core/test_import_projects.py``.
"""

from __future__ import annotations

import dataclasses

import pytest
from psycopg.errors import UniqueViolation

from openlibrary.core.imports.projects import ImportProject
from openlibrary.fastapi.imports.patches import ImportAccount, require_import_account

_BASE_PROJECT = ImportProject(
    id=7,
    owner="bookservice",
    name="default",
    batch_cycle_seconds=86400,
    config={},
    current_batch_id=1837,
    current_cycle_started=None,
    created=None,
    updated=None,
)


def _project(**overrides) -> ImportProject:
    return dataclasses.replace(_BASE_PROJECT, **overrides)


@pytest.fixture
def as_account(fastapi_client):
    """Override auth to run as a given account; clears the override after."""

    def _override(username: str = "bookservice", privileged: bool = False):
        fastapi_client.app.dependency_overrides[require_import_account] = lambda: ImportAccount(username=username, is_privileged=privileged)
        return fastapi_client

    yield _override
    fastapi_client.app.dependency_overrides.pop(require_import_account, None)


@pytest.fixture
def mock_model(monkeypatch):
    """Stub the async model so endpoint tests don't touch the DB."""
    state = {"get": _project(), "updated": None, "update_args": None, "raises": None, "batches": [], "created": None, "create_args": None, "create_raises": None}

    async def fake_get(project_id):
        return state["get"]

    async def fake_update(project_id, name=None, batch_cycle_seconds=None, config=None):
        state["update_args"] = {"project_id": project_id, "name": name, "batch_cycle_seconds": batch_cycle_seconds}
        if state["raises"]:
            raise state["raises"]
        return state["updated"]

    async def fake_batches(project_id):
        return state["batches"]

    async def fake_create(owner, name="default", batch_cycle_seconds=86400, config=None):
        state["create_args"] = {"owner": owner, "name": name, "batch_cycle_seconds": batch_cycle_seconds}
        if state["create_raises"]:
            raise state["create_raises"]
        return state["created"]

    monkeypatch.setattr("openlibrary.fastapi.imports.projects.ImportProjects.get", fake_get)
    monkeypatch.setattr("openlibrary.fastapi.imports.projects.ImportProjects.update_config", fake_update)
    monkeypatch.setattr("openlibrary.fastapi.imports.projects.ImportProjects.select_batches_by_project", fake_batches)
    monkeypatch.setattr("openlibrary.fastapi.imports.projects.ImportProjects.create", fake_create)
    return state


class TestOpenAPI:
    def test_put_in_openapi_schema(self, fastapi_client):
        schema = fastapi_client.get("/openapi.json").json()
        assert "/api/import/projects/{project_id}" in schema["paths"]
        put = schema["paths"]["/api/import/projects/{project_id}"]["put"]
        assert {"200", "400", "401", "404", "409"} <= set(put["responses"])

    def test_get_in_openapi_schema(self, fastapi_client):
        schema = fastapi_client.get("/openapi.json").json()
        get = schema["paths"]["/api/import/projects/{project_id}"]["get"]
        assert {"200", "401", "404"} <= set(get["responses"])

    def test_post_in_openapi_schema(self, fastapi_client):
        schema = fastapi_client.get("/openapi.json").json()
        assert "/api/import/projects" in schema["paths"]
        post = schema["paths"]["/api/import/projects"]["post"]
        assert {"201", "401", "409"} <= set(post["responses"])


class TestCreate:
    def test_create_returns_201_with_location(self, as_account, mock_model):
        mock_model["created"] = _project(id=42, owner="bookservice", name="imports", batch_cycle_seconds=3600)

        resp = as_account("bookservice").post("/api/import/projects", json={"name": "imports", "batch_cycle_seconds": 3600})

        assert resp.status_code == 201
        assert resp.headers["location"] == "/api/import/projects/42"
        payload = resp.json()
        assert payload["project_id"] == 42
        assert payload["name"] == "imports"
        assert payload["batch_cycle_seconds"] == 3600
        # Owner derives from the authenticated identity, not the body.
        assert mock_model["create_args"] == {"owner": "bookservice", "name": "imports", "batch_cycle_seconds": 3600}

    def test_create_defaults_batch_cycle(self, as_account, mock_model):
        mock_model["created"] = _project(id=42, owner="bookservice", name="imports")

        resp = as_account("bookservice").post("/api/import/projects", json={"name": "imports"})

        assert resp.status_code == 201
        assert mock_model["create_args"]["batch_cycle_seconds"] == 86400

    def test_create_is_public_for_any_account(self, as_account, mock_model):
        # No ImportsAPIalpha gate: a non-privileged account may create a Project.
        mock_model["created"] = _project(id=42, owner="newbie", name="imports")

        resp = as_account("newbie", privileged=False).post("/api/import/projects", json={"name": "imports"})

        assert resp.status_code == 201
        assert mock_model["create_args"]["owner"] == "newbie"

    def test_create_missing_name_is_422(self, as_account, mock_model):
        resp = as_account("bookservice").post("/api/import/projects", json={})
        assert resp.status_code == 422
        assert mock_model["create_args"] is None

    def test_create_empty_name_is_422(self, as_account, mock_model):
        resp = as_account("bookservice").post("/api/import/projects", json={"name": ""})
        assert resp.status_code == 422
        assert mock_model["create_args"] is None

    def test_create_non_positive_cycle_is_422(self, as_account, mock_model):
        resp = as_account("bookservice").post("/api/import/projects", json={"name": "imports", "batch_cycle_seconds": 0})
        assert resp.status_code == 422

    def test_create_duplicate_name_is_409(self, as_account, mock_model):
        mock_model["create_raises"] = UniqueViolation("duplicate")

        resp = as_account("bookservice").post("/api/import/projects", json={"name": "default"})

        assert resp.status_code == 409
        assert resp.headers["content-type"] == "application/problem+json"


class TestFetch:
    def test_owner_fetches_project_and_batches(self, as_account, mock_model):
        mock_model["get"] = _project(owner="bookservice", batch_cycle_seconds=86400)
        mock_model["batches"] = [
            {"id": 1837, "name": "patches:bookservice:7:abc", "submitter": "bookservice", "submit_time": None},
            {"id": 1700, "name": "patches:bookservice:7:old", "submitter": "bookservice", "submit_time": None},
        ]

        resp = as_account("bookservice").get("/api/import/projects/7")

        assert resp.status_code == 200
        payload = resp.json()
        # Symmetry: GET exposes batch_cycle_seconds, the exact field PUT accepts.
        assert payload["batch_cycle_seconds"] == 86400
        assert [b["batch_id"] for b in payload["batches"]] == [1837, 1700]

    def test_non_owner_fetch_is_404_hidden(self, as_account, mock_model):
        mock_model["get"] = _project(owner="someone_else")
        resp = as_account("bookservice", privileged=False).get("/api/import/projects/7")
        assert resp.status_code == 404
        assert resp.headers["content-type"] == "application/problem+json"

    def test_librarian_fetches_any(self, as_account, mock_model):
        mock_model["get"] = _project(owner="someone_else")
        resp = as_account("admin_user", privileged=True).get("/api/import/projects/7")
        assert resp.status_code == 200

    def test_missing_fetch_is_404(self, as_account, mock_model):
        mock_model["get"] = None
        resp = as_account("bookservice").get("/api/import/projects/999")
        assert resp.status_code == 404


class TestReconfigure:
    def test_owner_reconfigures_own_project(self, as_account, mock_model):
        mock_model["get"] = _project(owner="bookservice")
        mock_model["updated"] = _project(owner="bookservice", batch_cycle_seconds=3600)

        resp = as_account("bookservice").put("/api/import/projects/7", json={"batch_cycle_seconds": 3600})

        assert resp.status_code == 200
        assert resp.json()["batch_cycle_seconds"] == 3600
        assert mock_model["update_args"] == {"project_id": 7, "name": None, "batch_cycle_seconds": 3600}

    def test_owner_renames_own_project(self, as_account, mock_model):
        mock_model["get"] = _project(owner="bookservice", name="default")
        mock_model["updated"] = _project(owner="bookservice", name="imports")

        resp = as_account("bookservice").put("/api/import/projects/7", json={"name": "imports"})

        assert resp.status_code == 200
        assert resp.json()["name"] == "imports"
        assert mock_model["update_args"]["name"] == "imports"

    def test_librarian_reconfigures_any_project(self, as_account, mock_model):
        mock_model["get"] = _project(owner="someone_else")
        mock_model["updated"] = _project(owner="someone_else", batch_cycle_seconds=7200)

        resp = as_account("admin_user", privileged=True).put("/api/import/projects/7", json={"batch_cycle_seconds": 7200})

        assert resp.status_code == 200

    def test_non_owner_is_rejected_404_hidden(self, as_account, mock_model):
        # A non-privileged caller reconfiguring someone else's Project gets 404
        # (hidden, not 403, so ids cannot be probed) and no write is attempted.
        mock_model["get"] = _project(owner="someone_else")

        resp = as_account("bookservice", privileged=False).put("/api/import/projects/7", json={"batch_cycle_seconds": 3600})

        assert resp.status_code == 404
        assert resp.headers["content-type"] == "application/problem+json"
        assert mock_model["update_args"] is None  # never reached update_config

    def test_missing_project_is_404(self, as_account, mock_model):
        mock_model["get"] = None

        resp = as_account("bookservice").put("/api/import/projects/999", json={"batch_cycle_seconds": 3600})

        assert resp.status_code == 404
        assert resp.headers["content-type"] == "application/problem+json"

    def test_empty_body_is_400(self, as_account, mock_model):
        mock_model["get"] = _project(owner="bookservice")

        resp = as_account("bookservice").put("/api/import/projects/7", json={})

        assert resp.status_code == 400
        assert resp.headers["content-type"] == "application/problem+json"
        assert mock_model["update_args"] is None

    def test_non_positive_cycle_is_422(self, as_account, mock_model):
        # batch_cycle_seconds must be > 0 (pydantic gt=0) -> FastAPI 422.
        mock_model["get"] = _project(owner="bookservice")

        resp = as_account("bookservice").put("/api/import/projects/7", json={"batch_cycle_seconds": 0})

        assert resp.status_code == 422

    def test_duplicate_name_is_409(self, as_account, mock_model):
        mock_model["get"] = _project(owner="bookservice", name="default")
        mock_model["raises"] = UniqueViolation("duplicate")

        resp = as_account("bookservice").put("/api/import/projects/7", json={"name": "imports"})

        assert resp.status_code == 409
        assert resp.headers["content-type"] == "application/problem+json"
