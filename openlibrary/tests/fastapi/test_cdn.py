"""Tests for the /cdn proxy endpoints (FastAPI)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from openlibrary.core import async_cache


@pytest.fixture(autouse=True)
def empty_async_cache():
    """The cached fetches below would otherwise carry results from one test to the next."""
    asyncio.run(async_cache.cache.clear())
    yield
    asyncio.run(async_cache.cache.clear())


@pytest.fixture
def mock_upstream():
    """Patch the shared httpx client so no real network calls are made."""
    mock_response = MagicMock(spec=httpx.Response)
    mock_response.content = b"/* mocked JS */"
    mock_response.raise_for_status = MagicMock()

    mock_client = AsyncMock()
    mock_client.get = AsyncMock(return_value=mock_response)

    with patch("openlibrary.fastapi.cdn.get_async_session", return_value=mock_client):
        yield mock_client, mock_response


class TestIaJsCdn:
    """Tests for GET /cdn/archive.org/{filename}."""

    def test_donate_js_returns_200(self, fastapi_client, mock_upstream):
        """donate.js is proxied with correct status, headers, and body."""
        response = fastapi_client.get("/cdn/archive.org/donate.js")

        assert response.status_code == 200
        assert "text/javascript" in response.headers["content-type"]
        assert response.headers["cache-control"] == "max-age=86400"
        assert response.content == b"/* mocked JS */"

    def test_athena_js_returns_200(self, fastapi_client, mock_upstream):
        """athena.js is proxied with correct status, headers, and body."""
        response = fastapi_client.get("/cdn/archive.org/athena.js")

        assert response.status_code == 200
        assert "text/javascript" in response.headers["content-type"]
        assert response.headers["cache-control"] == "max-age=86400"
        assert response.content == b"/* mocked JS */"

    @pytest.mark.parametrize(
        "bad_name",
        ["evil.js", "../../etc/passwd", "donate.js.map", "athena.min.js", ""],
    )
    def test_various_invalid_filenames_return_404(self, fastapi_client, mock_upstream, bad_name):
        """Any filename that is not donate.js or athena.js must be rejected with 404."""
        response = fastapi_client.get(f"/cdn/archive.org/{bad_name}")
        assert response.status_code == 404

    def test_invalid_filename_does_not_call_upstream(self, fastapi_client, mock_upstream):
        """Upstream must not be called for disallowed filenames."""
        mock_client, _ = mock_upstream
        fastapi_client.get("/cdn/archive.org/evil.js")
        mock_client.get.assert_not_called()

    def test_upstream_error_returns_502(self, fastapi_client, mock_upstream):
        """If the upstream request fails with an HTTP error, a 502 Bad Gateway is returned."""
        _, mock_response = mock_upstream
        mock_response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "upstream error",
            request=MagicMock(),
            response=MagicMock(status_code=500),
        )

        response = fastapi_client.get("/cdn/archive.org/donate.js")

        assert response.status_code == 502

    def test_upstream_request_error_returns_502(self, fastapi_client, mock_upstream):
        """Network failures (timeout, DNS error, connection refused) return 502."""
        mock_client, _ = mock_upstream
        mock_client.get.side_effect = httpx.RequestError("connection refused")

        response = fastapi_client.get("/cdn/archive.org/donate.js")

        assert response.status_code == 502

    def test_upstream_404_returns_502(self, fastapi_client, mock_upstream):
        """If archive.org itself returns 404, we return 502, not 404.

        The path /cdn/archive.org/donate.js is valid (passed our allowlist),
        so a 404 from upstream is an upstream problem, not a bad path.
        """
        _, mock_response = mock_upstream
        mock_response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "not found",
            request=MagicMock(),
            response=MagicMock(status_code=404),
        )

        response = fastapi_client.get("/cdn/archive.org/donate.js")

        assert response.status_code == 502

    def test_upstream_called_with_correct_url(self, fastapi_client, mock_upstream):
        """The upstream URL must be https://archive.org/includes/{filename}."""
        mock_client, _ = mock_upstream
        fastapi_client.get("/cdn/archive.org/donate.js")

        mock_client.get.assert_called_once_with("https://archive.org/includes/donate.js", timeout=10.0, extensions={"server_timing": "ia-includes"})


def test_get_async_session_reuses_one_client_per_loop():
    """Requests on one event loop share a client instead of building one (and its TLS context) each time."""
    from openlibrary.fastapi import cdn  # noqa: PLC0415

    async def get_twice():
        first, second = cdn.get_async_session(), cdn.get_async_session()
        await first.aclose()
        return first, second

    first, second = asyncio.run(get_twice())
    assert first is second


SNIPPETS = [
    {"id": 1, "annotation": "https://archive.org/details/macklife0000mack/page/3/mode/2up?text=a+b%2Cc", "uri": None},
    {"id": 2, "annotation": None, "uri": "https://foobar.archive.org/details/annakarnina00tols/page/n7"},
    {"id": 3, "annotation": "https://evil.example/details/x/page/1", "uri": None},
    {"id": 4, "annotation": "https://archive.org.evil.example/details/x/page/1", "uri": None},
    {"id": 5, "annotation": "https://archive.org/details/macklife0000mack", "uri": None},
]
IMAGE_SERVER_URL = "https://ia800000.us.archive.org/BookReader/BookReaderPreview.php?id=macklife0000mack&page=3"
JPEG = b"\xff\xd8\xff\xe0 mocked jpeg"


class ImageUpstream:
    """archive.org stand-in: /download/ redirects to an image server."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.redirect_to = IMAGE_SERVER_URL
        self.content_type = "image/jpeg"
        self.status_code = 200
        self.error: Exception | None = None
        self.list_snippets = AsyncMock(return_value=SNIPPETS)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.error:
            raise self.error
        if request.url.path.startswith("/download/"):
            return httpx.Response(302, headers={"location": self.redirect_to})
        return httpx.Response(self.status_code, content=JPEG, headers={"content-type": self.content_type})


@pytest.fixture
def snippet_image_upstream():
    upstream = ImageUpstream()
    client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    with (
        patch("openlibrary.fastapi.cdn.snippets.list_snippets", new=upstream.list_snippets),
        patch("openlibrary.fastapi.cdn.get_async_session", return_value=client),
    ):
        yield upstream


class TestSnippetImage:
    """Tests for GET /cdn/snippets/{annotation_id}."""

    def test_streams_the_highlighted_page_from_archive_org_download(self, fastapi_client, snippet_image_upstream):
        response = fastapi_client.get("/cdn/snippets/1", follow_redirects=False)

        assert response.status_code == 200
        assert response.content == JPEG
        assert response.headers["content-type"] == "image/jpeg"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert [str(r.url) for r in snippet_image_upstream.requests] == [
            "https://archive.org/download/macklife0000mack/page/3?text=a+b%2Cc",
            IMAGE_SERVER_URL,
        ]

    def test_snippet_from_a_subdomain_is_fetched_from_archive_org(self, fastapi_client, snippet_image_upstream):
        response = fastapi_client.get("/cdn/snippets/2")

        assert response.status_code == 200
        assert str(snippet_image_upstream.requests[0].url) == "https://archive.org/download/annakarnina00tols/page/n7"

    @pytest.mark.parametrize("annotation_id", [3, 4, 5, 999])
    def test_unknown_or_unusable_snippet_returns_404(self, fastapi_client, snippet_image_upstream, annotation_id):
        response = fastapi_client.get(f"/cdn/snippets/{annotation_id}")

        assert response.status_code == 404
        assert snippet_image_upstream.requests == []

    @pytest.mark.parametrize(
        "path",
        [
            "/details/../page/1",
            "/details/./page/1",
            "/details/macklife0000mack/page/..",
            "/details/macklife0000mack/page/%2e%2e%2fmetadata",
            "/details/macklife0000mack/page/n7%2F..%2F..%2Fmetadata",
        ],
    )
    def test_dot_segment_or_percent_encoded_snippet_returns_404(self, fastapi_client, snippet_image_upstream, path):
        snippet_image_upstream.list_snippets.return_value = [{"id": 1, "annotation": f"https://archive.org{path}", "uri": None}]

        assert fastapi_client.get("/cdn/snippets/1").status_code == 404
        assert snippet_image_upstream.requests == []

    @pytest.mark.parametrize("content_type", ["text/html", "image/svg+xml"])
    def test_non_raster_response_returns_502(self, fastapi_client, snippet_image_upstream, content_type):
        snippet_image_upstream.content_type = content_type
        assert fastapi_client.get("/cdn/snippets/1").status_code == 502

    def test_image_server_error_returns_502(self, fastapi_client, snippet_image_upstream):
        snippet_image_upstream.status_code = 500
        assert fastapi_client.get("/cdn/snippets/1").status_code == 502

    def test_network_error_returns_502(self, fastapi_client, snippet_image_upstream):
        snippet_image_upstream.error = httpx.ConnectError("connection refused")
        assert fastapi_client.get("/cdn/snippets/1").status_code == 502

    def test_list_upstream_error_returns_502(self, fastapi_client, snippet_image_upstream):
        snippet_image_upstream.list_snippets.return_value = None
        assert fastapi_client.get("/cdn/snippets/1").status_code == 502


class TestGraphiteGraph:
    """Tests for GET /cdn/graphite/{name}."""

    def test_chart_is_fetched_once_and_cached(self, fastapi_client, mock_upstream):
        mock_client, mock_response = mock_upstream
        mock_response.content = b"PNG"

        for _ in range(2):
            response = fastapi_client.get("/cdn/graphite/unique-visitors")
            assert response.status_code == 200
            assert response.content == b"PNG"
            assert response.headers["content-type"] == "image/png"

        assert mock_client.get.await_count == 1

    def test_each_chart_is_cached_separately(self, fastapi_client, mock_upstream):
        mock_client, _ = mock_upstream

        fastapi_client.get("/cdn/graphite/unique-visitors")
        fastapi_client.get("/cdn/graphite/borrows-3-months")

        assert mock_client.get.await_count == 2

    def test_upstream_failure_is_cached_as_502(self, fastapi_client, mock_upstream):
        mock_client, _ = mock_upstream
        mock_client.get.side_effect = httpx.ConnectError("down")

        assert [fastapi_client.get("/cdn/graphite/unique-visitors").status_code for _ in range(2)] == [502, 502]
        assert mock_client.get.await_count == 1

    def test_unknown_chart_returns_404(self, fastapi_client, mock_upstream):
        mock_client, _ = mock_upstream

        assert fastapi_client.get("/cdn/graphite/not-a-chart").status_code == 404
        mock_client.get.assert_not_called()
