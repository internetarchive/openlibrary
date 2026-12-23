"""Tests for the FastAPI unlink (api/unlink) endpoint."""

from __future__ import annotations

import builtins
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, patch

import httpx2
from fastapi.testclient import TestClient

from infogami.infobase.client import ClientException
from openlibrary.core.auth import ExpiredTokenError, MissingKeyError
from openlibrary.fastapi.link import DEFAULT_UNLINK_COMMENT, _make_dark
from openlibrary.utils.request_context import RequestContextVars, req_context, site

if TYPE_CHECKING:
    import httpx2
    from fastapi.testclient import TestClient


class FakeEdition:
    def __init__(self, data: builtins.dict[str, Any]):
        self.key = data.get("key", "/books/OL1M")
        self._data = data

    def dict(self) -> builtins.dict[str, Any]:
        return dict(self._data)


def _unlink_post(
    client: TestClient,
    *,
    data: dict[str, str] | None = None,
    hmac_return_value: bool = True,
    hmac_side_effect: Exception | None = None,
    things_results: list[list[str]] | None = None,
    save_side_effect: Exception | None = None,
    path: str = "/api/unlink",
) -> tuple[httpx2.Response, MagicMock]:
    """POST to /api/unlink with standardized mocks.

    Sets up fake site, editions, and HMACToken mocks so tests only
    override what they need.
    """
    if data is None:
        data = {"digest": "d", "msg": "ocaid123|9999999999"}

    hmac_kw: dict[str, Any] = {}
    if hmac_side_effect is not None:
        hmac_kw["side_effect"] = hmac_side_effect
    else:
        hmac_kw["return_value"] = hmac_return_value

    fake_edition = FakeEdition(
        {
            "key": "/books/OL1M",
            "ocaid": "ocaid123",
            "source_records": ["ia:ocaid123", "other:xyz"],
        }
    )
    fake_site = MagicMock()
    fake_site.things.side_effect = things_results or [
        ["/books/OL1M"],
        [],
    ]
    fake_site.get_many.return_value = [fake_edition]
    fake_site.save.return_value = None
    if save_side_effect:
        fake_site.save.side_effect = save_side_effect

    _site_token = site.set(fake_site)
    _req_token = req_context.set(
        RequestContextVars(
            x_forwarded_for=None,
            user_agent=None,
            lang="en",
            solr_editions=True,
            print_disabled=False,
        )
    )
    try:
        with (
            patch("openlibrary.fastapi.link.HMACToken.verify", **hmac_kw),
            patch("openlibrary.fastapi.link.accounts.RunAs"),
        ):
            response = client.post(path, data=data)
    finally:
        site.reset(_site_token)
        req_context.reset(_req_token)

    return response, fake_site


class TestUnlinkIAOL:
    """Test the FastAPI /api/unlink endpoint."""

    def test_success(self, fastapi_client: TestClient):
        resp, fake_site = _unlink_post(fastapi_client)

        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}
        fake_site.get_many.assert_called_once_with(["/books/OL1M"])
        saved_data = fake_site.save.call_args[0][0]
        assert "ocaid" not in saved_data
        assert saved_data["source_records"] == ["other:xyz"]
        assert fake_site.save.call_args[0][1] == DEFAULT_UNLINK_COMMENT

    def test_json_suffix(self, fastapi_client: TestClient):
        resp, fake_site = _unlink_post(fastapi_client, path="/api/unlink.json")

        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}
        fake_site.get_many.assert_called_once_with(["/books/OL1M"])

    def test_json_suffix_no_editions_found(self, fastapi_client: TestClient):
        resp, _ = _unlink_post(
            fastapi_client,
            things_results=[[], []],
            path="/api/unlink.json",
        )
        assert resp.status_code == 404
        assert resp.content == b""

    def test_comment_passed_through(self, fastapi_client: TestClient):
        resp, fake_site = _unlink_post(
            fastapi_client,
            data={"digest": "d", "msg": "ocaid123|9999999999", "comment": "Wrong item"},
        )

        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}
        assert fake_site.save.call_args[0][1] == "Wrong item"

    def test_empty_comment_uses_default(self, fastapi_client: TestClient):
        resp, fake_site = _unlink_post(
            fastapi_client,
            data={"digest": "d", "msg": "ocaid123|9999999999", "comment": ""},
        )

        assert resp.status_code == 200
        assert fake_site.save.call_args[0][1] == DEFAULT_UNLINK_COMMENT

    def test_no_editions_found(self, fastapi_client: TestClient):
        resp, _ = _unlink_post(
            fastapi_client,
            things_results=[[], []],
        )
        assert resp.status_code == 404
        assert resp.content == b""

    def test_hmac_failure(self, fastapi_client: TestClient):
        resp, _ = _unlink_post(fastapi_client, hmac_return_value=False)
        assert resp.status_code == 401
        assert resp.json() == {"detail": "Unauthorized"}

    def test_expired_token(self, fastapi_client: TestClient):
        resp, _ = _unlink_post(fastapi_client, hmac_side_effect=ExpiredTokenError())
        assert resp.status_code == 401
        assert resp.json() == {"detail": "Unauthorized"}

    def test_value_error(self, fastapi_client: TestClient):
        resp, _ = _unlink_post(fastapi_client, hmac_side_effect=ValueError())
        assert resp.status_code == 401
        assert resp.json() == {"detail": "Unauthorized"}

    def test_missing_key_error(self, fastapi_client: TestClient):
        resp, _ = _unlink_post(fastapi_client, hmac_side_effect=MissingKeyError())
        assert resp.status_code == 503

    def test_malformed_msg_one_part(self, fastapi_client: TestClient):
        resp, _ = _unlink_post(fastapi_client, data={"digest": "d", "msg": "onlyone"})
        assert resp.status_code == 400
        assert resp.json()["error"] == "Invalid inputs"

    def test_empty_msg(self, fastapi_client: TestClient):
        resp, _ = _unlink_post(fastapi_client, data={"digest": "d", "msg": "|"})
        assert resp.status_code == 400
        assert resp.json()["error"] == "Invalid inputs"

    def test_save_failure(self, fastapi_client: TestClient):
        resp, _ = _unlink_post(
            fastapi_client,
            save_side_effect=ClientException("500 Internal Server Error", "Save failed"),
        )
        assert resp.status_code == 500
        assert resp.json()["error"] == "Save failed"


class TestMakeDark:
    """Test the _make_dark helper function."""

    def test_make_dark_no_comment_uses_default(self):
        edition = FakeEdition({"key": "/books/OL1M", "ocaid": "foo123", "source_records": ["ia:foo123"]})
        fake_site = MagicMock()

        _site_token = site.set(fake_site)
        try:
            with patch("openlibrary.fastapi.link.accounts.RunAs"):
                _make_dark(edition, "foo123")
        finally:
            site.reset(_site_token)

        comment = fake_site.save.call_args[0][1]
        assert comment == DEFAULT_UNLINK_COMMENT

    def test_make_dark_empty_comment_uses_default(self):
        edition = FakeEdition({"key": "/books/OL1M", "ocaid": "foo123", "source_records": ["ia:foo123"]})
        fake_site = MagicMock()

        _site_token = site.set(fake_site)
        try:
            with patch("openlibrary.fastapi.link.accounts.RunAs"):
                _make_dark(edition, "foo123", comment="")
        finally:
            site.reset(_site_token)

        comment = fake_site.save.call_args[0][1]
        assert comment == DEFAULT_UNLINK_COMMENT

    def test_make_dark_uses_caller_supplied_comment_verbatim(self):
        edition = FakeEdition({"key": "/books/OL1M", "ocaid": "foo123", "source_records": ["ia:foo123"]})
        fake_site = MagicMock()

        _site_token = site.set(fake_site)
        try:
            with patch("openlibrary.fastapi.link.accounts.RunAs"):
                _make_dark(edition, "foo123", comment="Wrong item linked during digitization")
        finally:
            site.reset(_site_token)

        comment = fake_site.save.call_args[0][1]
        assert comment == "Wrong item linked during digitization"

    def test_make_dark_still_strips_ocaid_and_source_record(self):
        edition = FakeEdition({"key": "/books/OL1M", "ocaid": "foo123", "source_records": ["ia:foo123", "other:xyz"]})
        fake_site = MagicMock()

        _site_token = site.set(fake_site)
        try:
            with patch("openlibrary.fastapi.link.accounts.RunAs"):
                _make_dark(edition, "foo123", comment="Wrong Item")
        finally:
            site.reset(_site_token)

        data = fake_site.save.call_args[0][0]
        assert "ocaid" not in data
        assert data["source_records"] == ["other:xyz"]
