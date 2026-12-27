from urllib.parse import parse_qs

import httpx2
import pytest

from ..solr import Solr


def test_prepare_select():
    solr = Solr("http://localhost:8983/solr")
    assert solr._prepare_select("foo") == "foo"

    assert solr._prepare_select({"isbn": "1234567890"}) == 'isbn:"1234567890"'
    assert solr._prepare_select({"isbn": ["1234567890", "9876543210"]}) == 'isbn:("1234567890" OR "9876543210")'

    assert solr._prepare_select({"publish_year": ("1990", "2000")}) == "publish_year:[1990 TO 2000]"


def _solr_recording_requests(requests: list[httpx2.Request], body: dict) -> Solr:
    solr = Solr("http://localhost:8983/solr")

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, json=body)

    solr.get_async_session = lambda: httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    return solr


@pytest.mark.asyncio
async def test_select_async_sends_request_label():
    requests: list[httpx2.Request] = []
    solr = _solr_recording_requests(requests, {"response": {"numFound": 0, "docs": []}})

    await solr.select_async("type:work", rows=1, request_label="NEARBY_BOOKS")

    params = requests[0].url.params
    assert params["ol.label"] == "NEARBY_BOOKS"
    assert "request.label" not in params


@pytest.mark.asyncio
async def test_get_many_async_sends_request_label():
    requests: list[httpx2.Request] = []
    solr = _solr_recording_requests(requests, {"response": {"docs": []}})

    await solr.get_many_async(["/works/OL1W"], request_label="BOOKS_API")

    assert parse_qs(requests[0].content.decode())["ol.label"] == ["BOOKS_API"]
