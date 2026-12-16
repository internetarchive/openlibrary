"""Imports UI moved from ``/import*`` to ``/imports*`` (#14960).

These tests pin three things:

- the UI pages now serve at their ``/imports`` / ``/imports/batches`` paths;
- every retired ``/import`` / ``/import/batch*`` / ``/import/preview`` path
  permanently redirects to its new home (status + ``Location``), preserving the
  query string, and using a method-preserving 308 for POSTs;
- the import **API** surface is untouched -- ``/import/preview.json`` stays on
  FastAPI and no ``/imports/preview.json`` was created.
"""

import pytest
import web

from openlibrary.plugins.importapi import import_ui
from openlibrary.plugins.openlibrary import code


def _set_ctx(monkeypatch, path, query=""):
    for name, value in {
        "path": path,
        "home": "",
        "realhome": "",
        "query": query,
        "headers": [],
        "status": None,
    }.items():
        monkeypatch.setattr(web.ctx, name, value, raising=False)


class TestUIRoutesMoved:
    def test_batch_pages_serve_under_imports_batches(self):
        assert code.batch_imports.path == "/imports/batches/new"
        assert code.BatchImportList.path == r"/imports/batches"
        assert code.BatchImportView.path == r"/imports/batches/(\d+)"
        assert code.BatchImportApprove.path == r"/imports/batches/approve/(\d+)"
        assert code.BatchImportRetryFailed.path == r"/imports/batches/retry_failed/(\d+)"
        assert code.BatchImportPause.path == r"/imports/batches/pause/(\d+)"
        assert code.BatchImportPendingView.path == r"/imports/batches/pending"

    def test_preview_page_serves_under_imports(self):
        assert import_ui.import_preview.path == "/imports/preview"


class TestHomeRedirect:
    @pytest.mark.parametrize(
        ("query", "expected"),
        [("", "/imports"), ("?tab=direct", "/imports?tab=direct")],
    )
    def test_import_redirects_to_imports(self, monkeypatch, query, expected):
        _set_ctx(monkeypatch, "/import", query)
        with pytest.raises(web.Redirect):
            code.LegacyImportHomeRedirect().GET()
        assert web.ctx.status.startswith("301")
        assert dict(web.ctx.headers)["Location"] == expected


class TestBatchRedirect:
    @pytest.mark.parametrize(
        ("rest", "query", "expected"),
        [
            (None, "", "/imports/batches"),
            ("/new", "", "/imports/batches/new"),
            ("/5", "?page=2&sort=added_time+asc", "/imports/batches/5?page=2&sort=added_time+asc"),
            ("/approve/5", "", "/imports/batches/approve/5"),
            ("/retry_failed/5", "", "/imports/batches/retry_failed/5"),
            ("/pause/5", "", "/imports/batches/pause/5"),
            ("/pending", "?status=failed", "/imports/batches/pending?status=failed"),
        ],
    )
    def test_get_is_301_to_imports_batches(self, monkeypatch, rest, query, expected):
        _set_ctx(monkeypatch, "/import/batch" + (rest or ""), query)
        with pytest.raises(web.Redirect):
            code.LegacyImportBatchRedirect().GET(rest)
        assert web.ctx.status.startswith("301")
        assert dict(web.ctx.headers)["Location"] == expected

    @pytest.mark.parametrize("rest", ["/new", "/approve/5", "/retry_failed/5", "/pause/5"])
    def test_post_is_308_method_preserving(self, monkeypatch, rest):
        _set_ctx(monkeypatch, "/import/batch" + rest)
        with pytest.raises(web.Redirect):
            code.LegacyImportBatchRedirect().POST(rest)
        assert web.ctx.status.startswith("308")
        assert dict(web.ctx.headers)["Location"] == "/imports/batches" + rest


class TestPreviewRedirect:
    @pytest.mark.parametrize(
        ("query", "expected"),
        [("", "/imports/preview"), ("?provider=amazon", "/imports/preview?provider=amazon")],
    )
    def test_get_is_301(self, monkeypatch, query, expected):
        _set_ctx(monkeypatch, "/import/preview", query)
        monkeypatch.setattr(web.ctx, "encoding", None, raising=False)
        with pytest.raises(web.Redirect):
            import_ui.LegacyImportPreviewRedirect().GET()
        assert web.ctx.status.startswith("301")
        assert dict(web.ctx.headers)["Location"] == expected

    def test_post_is_308(self, monkeypatch):
        _set_ctx(monkeypatch, "/import/preview")
        monkeypatch.setattr(web.ctx, "encoding", None, raising=False)
        with pytest.raises(web.Redirect):
            import_ui.LegacyImportPreviewRedirect().POST()
        assert web.ctx.status.startswith("308")
        assert dict(web.ctx.headers)["Location"] == "/imports/preview"

    def test_json_encoding_is_not_redirected(self, monkeypatch):
        """``/import/preview.json`` is the FastAPI API and must never be 301'd
        onto a path with no API route."""
        _set_ctx(monkeypatch, "/import/preview.json")
        monkeypatch.setattr(web.ctx, "encoding", "json", raising=False)
        with pytest.raises(web.HTTPError) as exc:
            import_ui.LegacyImportPreviewRedirect().GET()
        # 404, not a redirect, and no Location rewrite onto a non-existent API path
        assert not isinstance(exc.value, web.Redirect)
        assert web.ctx.status.startswith("404")
        assert "Location" not in dict(web.ctx.headers)


class TestApiUntouched:
    def test_preview_json_api_still_at_import_not_imports(self):
        from openlibrary.fastapi.importapi import router

        paths = {route.path for route in router.routes}  # type: ignore[attr-defined]
        assert "/import/preview.json" in paths
        assert "/imports/preview.json" not in paths
