"""The carousel partials and /search.json when Solr is unavailable, with only Solr's HTTP transport faked."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import httpx2
import pytest

from openlibrary.core import async_cache
from openlibrary.plugins.upstream.utils import get_languages
from openlibrary.utils.request_context import RequestContextVars, req_context, site
from openlibrary.utils.solr import Solr

if TYPE_CHECKING:
    from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def english_visitor():
    """A visitor's request context, on a site with no records: the queries and cards read it."""
    context_token = req_context.set(RequestContextVars(x_forwarded_for=None, user_agent=None, lang="en", solr_editions=True, print_disabled=False))
    empty_site = MagicMock()
    empty_site.things.return_value = []
    empty_site.get_many.return_value = []
    empty_site.get_user.return_value = None
    site_token = site.set(empty_site)
    asyncio.run(async_cache.cache.clear())
    get_languages.cache_clear()
    yield
    get_languages.cache_clear()
    site.reset(site_token)
    req_context.reset(context_token)


def unreachable(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectTimeout("timed out", request=request)


def error_response(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(500, json={"error": {"msg": "no servers hosting shard", "code": 500}})


def proxy_error(request: httpx2.Request) -> httpx2.Response:
    """What HAProxy answers when it can't reach any Solr server."""
    return httpx2.Response(503, html="<html><body><h1>503 Service Unavailable</h1></body></html>")


def healthy(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(
        200, json={"response": {"numFound": 1, "start": 0, "numFoundExact": True, "docs": [{"key": "/works/OL1W", "title": "Recovered Book"}]}}
    )


@pytest.mark.parametrize("outage", [unreachable, error_response, proxy_error])
@pytest.mark.parametrize(
    "url",
    ["/partials/LazyCarousel.json?query=subject%3Alove", "/partials/HomeGenre.json?genre=featured", "/search.json?q=love&fields=key,title"],
    ids=["LazyCarousel", "HomeGenre", "search.json"],
)
def test_solr_outage_is_a_503_that_is_not_cached(fastapi_client: TestClient, caplog, url: str, outage):
    handler = outage

    def answer(request: httpx2.Request) -> httpx2.Response:
        return handler(request)

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(answer))
    solr = Solr("http://solr.example/solr/openlibrary")
    solr.get_async_session = lambda: client

    with (
        patch("openlibrary.plugins.worksearch.search._ACTIVE_SOLR", solr),
        # Set by the web.py plugin setup, which tests don't run.
        patch("openlibrary.plugins.worksearch.code.solr_select_url", f"{solr.base_url}/select", create=True),
    ):
        with caplog.at_level(logging.WARNING, logger="openlibrary.fastapi.shared.site_page"):
            response = fastapi_client.get(url)

        assert response.status_code == 503
        assert response.headers["cache-control"] == "no-store"
        assert "Solr unavailable" in caplog.text

        handler = healthy
        response = fastapi_client.get(url)

    assert response.status_code == 200
    assert "Recovered Book" in response.text
