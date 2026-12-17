import httpx
import pytest

from openlibrary.core import ia


def test_get_metadata(monkeypatch):
    metadata = {
        "metadata": {
            "title": "Foo",
            "identifier": "foo00bar",
            "collection": ["printdisabled", "inlibrary"],
        }
    }

    monkeypatch.setattr(ia, "get_api_response", lambda *args: metadata)
    assert ia.get_metadata("foo00bar") == {
        "title": "Foo",
        "identifier": "foo00bar",
        "collection": ["printdisabled", "inlibrary"],
        "access-restricted": False,
        "_filenames": [],
    }


def test_get_metadata_empty(monkeypatch):
    monkeypatch.setattr(ia, "get_api_response", lambda *args: {})
    assert ia.get_metadata("foo02bar") == {}


def mock_archive_org(monkeypatch, handler):
    """Answer ``ia.get_async_session()`` requests with ``handler``; returns the list of requested URLs."""
    requested = []

    def record(request):
        requested.append(str(request.url))
        return handler(request)

    monkeypatch.setattr(ia, "get_async_session", lambda: httpx.AsyncClient(transport=httpx.MockTransport(record)))
    return requested


@pytest.mark.asyncio
async def test_get_metadata_async_caches_the_item(monkeypatch):
    item = {"metadata": {"identifier": "async01bar", "collection": ["inlibrary"]}, "files": [{"name": "a.pdf"}]}
    requested = mock_archive_org(monkeypatch, lambda request: httpx.Response(200, json=item))

    expected = {"identifier": "async01bar", "collection": ["inlibrary"], "access-restricted": False, "_filenames": ["a.pdf"]}
    assert await ia.get_metadata_async("async01bar") == expected
    assert await ia.get_metadata_async("async01bar") == expected
    assert requested == ["https://archive.org/metadata/async01bar"]


@pytest.mark.asyncio
async def test_get_metadata_async_remembers_a_failure_without_caching_it(monkeypatch):
    requested = mock_archive_org(monkeypatch, lambda request: httpx.Response(503))

    assert await ia.get_metadata_async("async02bar") == {}
    assert await ia.get_metadata_async("async02bar") == {}
    assert len(requested) == 1

    await ia.async_cache.cache.delete("ia.get_metadata_async.failed:async02bar")
    requested = mock_archive_org(monkeypatch, lambda request: httpx.Response(200, json={"metadata": {"identifier": "async02bar"}}))
    assert (await ia.get_metadata_async("async02bar"))["identifier"] == "async02bar"
    assert len(requested) == 1
