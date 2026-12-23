"""Tests for the cover manager endpoints in openlibrary/fastapi/covers.py."""

from __future__ import annotations

import io
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest
import web
from fastapi.testclient import TestClient
from PIL import Image as PILImage

from infogami.infobase import client
from openlibrary.fastapi.auth import AuthenticatedUser
from openlibrary.utils.request_context import RequestContextVars, req_context, site

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

    from openlibrary.fastapi.auth import AuthenticatedUser

STATE: dict = {
    "key": "/books/OL1M",
    "current": None,
    "suggested": "suggestion:archive-cover",
    "items": [
        {"id": "suggestion:archive-cover", "kind": "archive_cover", "suggestion": "archive-cover", "thumb": "cover_w360.jpg"},
        {"id": "suggestion:edition-70", "kind": "edition", "suggestion": "edition-70", "thumb": "70-M.jpg", "details": ["Penguin", "1994"]},
    ],
}


@pytest.fixture
def doc(monkeypatch: pytest.MonkeyPatch):
    """An edition the current (writing) user may edit."""
    fake_site = MagicMock()
    edition = MagicMock(key="/books/OL1M", type=web.storage(key="/type/edition"))
    fake_site.get.return_value = edition
    fake_site.can_write.return_value = True
    site.set(fake_site)
    req_context.set(RequestContextVars(x_forwarded_for="1.2.3.4", user_agent=None, lang="en", solr_editions=True, print_disabled=False))
    user = MagicMock(key="/people/testuser", displayname="Test User")
    user.is_read_only.return_value = False
    monkeypatch.setattr("openlibrary.fastapi.covers.get_current_user", lambda: user)
    monkeypatch.setattr("openlibrary.fastapi.covers.cover_manager_state", lambda d: STATE)
    return edition


def test_requires_login(fastapi_client: TestClient, doc):
    assert fastapi_client.get("/books/OL1M/covers.json").status_code == 401


def test_lists_images(fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, doc):
    response = fastapi_client.get("/books/OL1M/covers.json")
    assert response.status_code == 200
    body = response.json()
    body["items"] = [{k: v for k, v in item.items() if v is not None} for item in body["items"]]
    assert body == STATE


def test_only_books_works_and_authors(fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, doc):
    doc.type = web.storage(key="/type/page")
    assert fastapi_client.get("/books/OL1M/covers.json").status_code == 404


def save(fastapi_client: TestClient, changes: dict, files=()):
    """POST the dialog's changes as form fields, with `files` as (name, bytes, type) tuples."""
    data = {name: [str(v) for v in value] if isinstance(value, list) else str(value) for name, value in changes.items()}
    return fastapi_client.post("/books/OL1M/covers.json", data=data, files=[("files", f) for f in files])


def png(width=300, height=450) -> bytes:
    out = io.BytesIO()
    PILImage.new("RGB", (width, height)).save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def applied(monkeypatch: pytest.MonkeyPatch):
    """apply_cover_changes's keyword arguments, per call; it answers with the first image picked or added."""
    calls = []

    def fake(doc, **kwargs):
        calls.append(kwargs)
        return kwargs["image_id"] or 7

    monkeypatch.setattr("openlibrary.fastapi.covers.apply_cover_changes", fake)
    return calls


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch):
    """Files sent to the coverstore; each gets the next id from 500."""
    calls = []

    def fake(category, olid, **kwargs):
        calls.append((category, olid, kwargs["data"].read()))
        return web.storage(id=499 + len(calls))

    monkeypatch.setattr("openlibrary.fastapi.covers.upload_to_coverstore", fake)
    return calls


def test_read_only_patrons_cannot_save(fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, doc, monkeypatch: pytest.MonkeyPatch):
    user = MagicMock()
    user.is_read_only.return_value = True
    monkeypatch.setattr("openlibrary.fastapi.covers.get_current_user", lambda: user)
    assert save(fastapi_client, {"image_id": 1}).status_code == 403


def test_save(fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, doc, applied, stored):
    response = save(fastapi_client, {"image_id": 7, "removed": [3, 4]})
    assert response.status_code == 200
    assert response.json() == {"cover_id": 7}
    assert stored == []
    assert {k: applied[0][k] for k in ("image_id", "suggestion", "added", "removed", "ip")} == {
        "image_id": 7,
        "suggestion": None,
        "added": [],
        "removed": [3, 4],
        "ip": "1.2.3.4",
    }


def test_save_stores_the_files_it_carries_and_can_pick_one(fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, doc, applied, stored):
    image = png()
    response = save(fastapi_client, {"upload": 1}, files=[("image.png", image, "image/png"), ("image.png", image, "image/png")])
    assert response.status_code == 200
    assert [(category, olid, data == image) for category, olid, data in stored] == [("b", "OL1M", True), ("b", "OL1M", True)]
    assert (applied[0]["image_id"], applied[0]["added"]) == (501, [500, 501])


def test_save_with_no_selection_can_leave_no_cover(fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, doc, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("openlibrary.fastapi.covers.apply_cover_changes", lambda doc, **kwargs: None)
    response = save(fastapi_client, {"removed": [3]})
    assert response.status_code == 200
    assert response.json() == {"cover_id": None}


@pytest.mark.parametrize(
    ("files", "detail"),
    [
        ([("notes.txt", b"hello", "text/plain")], "Unsupported file extension"),
        ([("image.png", png()[:100], "image/png")], "Not a valid image file"),  # cut off partway
    ],
)
def test_save_stores_nothing_when_a_file_is_not_an_image(
    fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, doc, applied, stored, files: list[Any], detail: str
):
    response = save(fastapi_client, {}, files=[("image.png", png(), "image/png"), *files])
    assert response.status_code == 415
    assert response.json()["detail"] == detail
    assert stored == []
    assert applied == []


def test_save_takes_at_most_ten_files(fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, doc, applied, stored):
    response = save(fastapi_client, {}, files=[("image.png", png(10, 10), "image/png")] * 11)
    assert response.status_code == 400
    assert stored == []


def test_save_rejects_files_too_large_together(
    fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, doc, applied, stored, monkeypatch: pytest.MonkeyPatch
):
    image = png()
    monkeypatch.setattr("openlibrary.fastapi.covers.MAX_TOTAL_BYTES", len(image) + 1)
    response = save(fastapi_client, {}, files=[("image.png", image, "image/png")] * 2)
    assert response.status_code == 413
    assert stored == []


def test_save_checks_the_picked_image_before_storing_files(fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, doc, applied, stored):
    doc.get_covers.return_value = []
    response = save(fastapi_client, {"image_id": 5}, files=[("image.png", png(), "image/png")])
    assert response.status_code == 400
    assert stored == []
    assert applied == []


def test_save_rejects_an_upload_index_past_the_files(fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, doc, applied, stored):
    assert save(fastapi_client, {"upload": 1}, files=[("image.png", png(), "image/png")]).status_code == 400
    assert stored == []


def test_save_passes_the_reason_on(fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, doc, applied):
    assert save(fastapi_client, {"image_id": 7, "reason": "other", "reason_note": "Movie tie-in"}).status_code == 200
    assert (applied[0]["reason"], applied[0]["reason_note"]) == ("other", "Movie tie-in")


@pytest.mark.parametrize(
    "changes",
    [
        {"image_id": 7, "reason": "bored"},
        {"image_id": 7, "reason": "other", "reason_note": "x" * 201},
        {"image_id": 7, "suggestion": "archive-cover"},
        {"image_id": 7, "upload": 0},
        {"removed": list(range(101))},
        {"removed": ["three"]},
    ],
)
def test_save_rejects_bad_changes(fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, doc, changes: dict[str, Any]):
    assert save(fastapi_client, changes).status_code == 422


def test_save_errors_name_the_field(fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, doc):
    response = save(fastapi_client, {"image_id": 7, "reason": "other", "reason_note": "x" * 201})
    assert [error["loc"] for error in response.json()["detail"]] == [["body", "reason_note"]]


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (ValueError("not this book's image"), 400),
        (RuntimeError("coverstore down"), 502),
        (client.ClientException("403 Forbidden", "Permission denied"), 403),
    ],
)
def test_save_errors(fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, doc, monkeypatch: pytest.MonkeyPatch, error, code: int):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr("openlibrary.fastapi.covers.apply_cover_changes", fail)
    response = save(fastapi_client, {"image_id": 7})
    assert response.status_code == code
    assert response.json()["detail"] == str(error)


def test_a_failed_store_is_a_bad_gateway(fastapi_client: TestClient, mock_authenticated_user: AuthenticatedUser, doc, applied, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("openlibrary.fastapi.covers.upload_to_coverstore", lambda *a, **k: web.storage(error="down"))
    response = save(fastapi_client, {"upload": 0}, files=[("image.png", png(), "image/png")])
    assert response.status_code == 502
    assert applied == []
