"""Tests for the iannotate snippets client (openlibrary.core.snippets)."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import httpx2

from openlibrary.core import snippets


def _run(coro_fn, handler):
    """Run a client call with httpx2 wired to a MockTransport running `handler`,
    and the service URL pinned, so nothing touches the network."""
    transport = httpx2.MockTransport(handler)
    with (
        patch.object(snippets, "_iannotate_url", lambda: "http://iannotate.test"),
        patch.object(snippets, "get_async_session", lambda: httpx2.AsyncClient(transport=transport)),
    ):
        return asyncio.run(coro_fn())


def _run_delete(snippet_id, handler):
    return _run(lambda: snippets.delete_snippet(snippet_id), handler)


def _run_list(handler):
    return _run(snippets.list_snippets, handler)


def test_delete_snippet_sends_delete_to_annotations_with_id():
    seen = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["id"] = request.url.params.get("id")
        return httpx2.Response(200, json={"deleted": True, "id": 42})

    result = _run_delete(42, handler)

    assert result is True
    assert seen["method"] == "DELETE"
    assert seen["path"] == "/annotations"
    assert seen["id"] == "42"


def test_delete_snippet_returns_false_on_404():
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(404, json={"detail": "not found"})

    assert _run_delete(999, handler) is False


def test_delete_snippet_returns_false_when_service_unreachable():
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("iannotate down")

    assert _run_delete(1, handler) is False


def test_delete_snippet_returns_false_when_backend_reports_not_deleted():
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"deleted": False})

    assert _run_delete(7, handler) is False


def test_list_snippets_returns_every_snippet():
    rows = [{"id": 1, "annotation": "https://archive.org/details/x/page/1"}, {"id": 2}]

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "GET"
        assert request.url.path == "/annotations"
        return httpx2.Response(200, json=rows)

    assert _run_list(handler) == rows


def test_list_snippets_returns_none_on_an_http_error():
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(500, text="boom")

    assert _run_list(handler) is None


def test_list_snippets_returns_none_when_service_unreachable():
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("iannotate down")

    assert _run_list(handler) is None
