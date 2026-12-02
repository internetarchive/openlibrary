"""A failed Solr query answers 503 on every route, instead of crashing on the missing response."""

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

# The web.py plugin setup, which loads plugins.openlibrary.partials before worksearch.code is imported.
import openlibrary.plugins.openlibrary.code  # noqa: F401
from openlibrary.fastapi.shared.site_page import SitePage, SitePageRoute, solr_unavailable_handler
from openlibrary.plugins.openlibrary.home import get_featured_subjects
from openlibrary.plugins.worksearch import code as worksearch_code
from openlibrary.plugins.worksearch.code import SearchResponse
from openlibrary.plugins.worksearch.subjects import get_subject, get_subject_async
from openlibrary.utils.request_context import RequestContextVars, req_context
from openlibrary.utils.solr import SolrUnavailableError

pages = APIRouter(route_class=SitePageRoute)


@pages.get("/solr-down-page")
async def solr_down_page() -> SitePage:
    raise SolrUnavailableError("timeout")


def failed_response() -> SearchResponse:
    return SearchResponse.from_solr_result(None, sort="", solr_select="", time=0.1)


def test_page_route_answers_503_in_the_site_shell(site_page_app):
    response = TestClient(site_page_app(pages)).get("/solr-down-page")

    assert response.status_code == 503
    assert response.headers["retry-after"] == "30"
    assert response.headers["cache-control"] == "no-store"
    assert "<title>solr-down-page | Open Library</title>" in response.text
    assert "temporarily unavailable" in response.text


def test_json_route_answers_503_with_a_json_body():
    app = FastAPI()
    app.add_exception_handler(SolrUnavailableError, solr_unavailable_handler)

    @app.get("/search.json")
    async def search() -> dict:
        raise SolrUnavailableError("timeout")

    response = TestClient(app).get("/search.json")

    assert response.status_code == 503
    assert response.headers["retry-after"] == "30"
    assert response.headers["cache-control"] == "no-store"
    assert "temporarily unavailable" in response.json()["detail"]


@pytest.mark.asyncio
async def test_work_search_raises_when_solr_fails():
    with pytest.raises(SolrUnavailableError):
        await worksearch_code._process_solr_search_response(failed_response(), "key")


@pytest.mark.asyncio
async def test_subject_engine_raises_when_solr_fails(monkeypatch):
    async def run_solr_query_async(*args, **kwargs):
        return failed_response()

    monkeypatch.setattr(worksearch_code, "run_solr_query_async", run_solr_query_async)

    with pytest.raises(SolrUnavailableError):
        await get_subject_async("/subjects/love")


@pytest.mark.asyncio
async def test_subject_without_raise_on_error_keeps_the_missing_count(monkeypatch):
    """web.py's get_subject callers read work_count themselves; they have no 503 handler."""

    async def run_solr_query_async(*args, **kwargs):
        return failed_response()

    monkeypatch.setattr(worksearch_code, "run_solr_query_async", run_solr_query_async)

    req_context.set(RequestContextVars(None, "test", "en", False, False))
    subject = await get_subject_async("/subjects/love", raise_on_error=False)

    assert subject.work_count is None
    assert subject.works == []


def test_webpy_get_subject_keeps_the_missing_count_when_solr_fails(monkeypatch):
    """The sync wrapper web.py calls (the homepage's featured subjects, /opds) must not raise."""

    async def run_solr_query_async(*args, **kwargs):
        return failed_response()

    monkeypatch.setattr(worksearch_code, "run_solr_query_async", run_solr_query_async)
    req_context.set(RequestContextVars(None, "test", "en", False, False))

    subject = get_subject("/subjects/love", limit=0)

    assert subject.work_count is None


def test_featured_subjects_render_without_counts_when_solr_fails(monkeypatch):
    async def run_solr_query_async(*args, **kwargs):
        return failed_response()

    monkeypatch.setattr(worksearch_code, "run_solr_query_async", run_solr_query_async)
    req_context.set(RequestContextVars(None, "test", "en", False, False))

    featured = get_featured_subjects()

    assert featured
    assert all(subject["key"].startswith("/subjects/") and subject["work_count"] is None for subject in featured)
