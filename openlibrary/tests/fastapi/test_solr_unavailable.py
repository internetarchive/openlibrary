"""A failed Solr query answers 503 on every route, instead of crashing on the missing response."""

from __future__ import annotations

import logging
from collections.abc import Callable

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

# The web.py plugin setup, which loads plugins.openlibrary.partials before worksearch.code is imported.
import openlibrary.plugins.openlibrary.code  # noqa: F401
from openlibrary.fastapi.shared.site_page import SitePage, SitePageRoute
from openlibrary.plugins.openlibrary.home import get_featured_subjects
from openlibrary.plugins.worksearch import code as worksearch_code
from openlibrary.plugins.worksearch.code import SearchResponse
from openlibrary.plugins.worksearch.subjects import get_subject_async
from openlibrary.utils.request_context import RequestContextVars, req_context
from openlibrary.utils.solr import SolrUnavailableError

SOLR_SELECT = "https://solr.example/solr/openlibrary/select?q=love"

pages = APIRouter(route_class=SitePageRoute)


@pages.get("/solr-down-page")
async def solr_down_page() -> SitePage:
    raise SolrUnavailableError("timeout", solr_select=SOLR_SELECT)


def failed_response() -> SearchResponse:
    return SearchResponse.from_solr_result(None, sort="", solr_select=SOLR_SELECT, time=0.1)


def test_page_route_answers_503_in_the_site_shell(site_page_app: Callable[..., FastAPI]):
    response = TestClient(site_page_app(pages)).get("/solr-down-page")

    assert response.status_code == 503
    assert response.headers["retry-after"] == "30"
    assert response.headers["cache-control"] == "no-store"
    assert "<title>Temporarily unavailable | Open Library</title>" in response.text
    assert "temporarily unavailable" in response.text


def test_page_route_logs_the_failed_query(site_page_app: Callable[..., FastAPI], caplog):
    """A handled 503 never reaches Sentry, so the log is the only record of what Solr was asked.

    A warning, not an error: an outage is expected and must not open a Sentry issue.
    """
    with caplog.at_level(logging.WARNING, logger="openlibrary.fastapi.shared.site_page"):
        TestClient(site_page_app(pages)).get("/solr-down-page")

    [record] = [r for r in caplog.records if r.name == "openlibrary.fastapi.shared.site_page"]
    assert record.levelno == logging.WARNING
    assert record.exc_info is None
    assert "Solr unavailable: timeout" in record.getMessage()
    assert SOLR_SELECT in record.getMessage()


@pytest.mark.asyncio
async def test_work_search_raises_when_solr_fails():
    with pytest.raises(SolrUnavailableError) as exc_info:
        await worksearch_code._process_solr_search_response(failed_response(), "key")

    assert exc_info.value.solr_select == SOLR_SELECT


@pytest.mark.asyncio
async def test_subject_engine_raises_when_solr_fails(monkeypatch: pytest.MonkeyPatch):
    async def run_solr_query_async(*args, **kwargs):
        return failed_response()

    monkeypatch.setattr(worksearch_code, "run_solr_query_async", run_solr_query_async)

    with pytest.raises(SolrUnavailableError):
        await get_subject_async("/subjects/love")


def test_webpy_featured_subjects_keep_the_missing_count_when_solr_fails(monkeypatch: pytest.MonkeyPatch):
    async def run_solr_query_async(*args, **kwargs):
        return failed_response()

    monkeypatch.setattr(worksearch_code, "run_solr_query_async", run_solr_query_async)
    req_context.set(RequestContextVars(None, "test", "en", False, False))

    featured = get_featured_subjects()

    assert featured
    assert all(subject["key"].startswith("/subjects/") and subject["work_count"] is None for subject in featured)
