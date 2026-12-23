"""/search.json?suggest=true shares Solr's answers between people typing the same letters."""

import contextlib
from unittest.mock import patch

import httpx2
import pytest

from openlibrary.core import async_cache
from openlibrary.utils.request_context import create_context_for_script, req_context


def solr_answer(num_found=1, status=200, **header):
    docs = [{"key": "/works/OL1W", "title": "Dune"}] if num_found else []
    return httpx2.Response(status, json={"responseHeader": header, "response": {"numFound": num_found, "numFoundExact": True, "start": 0, "docs": docs}})


@pytest.fixture
def solr(fastapi_client):
    async_cache.cache.setup("mem://")
    token = req_context.set(create_context_for_script())
    with (
        patch("openlibrary.plugins.worksearch.code.solr_select_url", "http://solr/select", create=True),
        patch("openlibrary.plugins.worksearch.search.execute_solr_query_async", side_effect=lambda *_: solr_answer()) as suggestion,
        patch("openlibrary.plugins.worksearch.code.execute_solr_query_async", new=suggestion),
    ):
        yield suggestion
    req_context.reset(token)
    async_cache.cache.setup("mem://")


def search(client, **params):
    return client.get("/search.json", params={"q": "dune", "fields": "key,title", "suggest": "true", **params})


def test_the_same_letters_ask_solr_once(fastapi_client, solr):
    first, second = search(fastapi_client), search(fastapi_client)
    assert first.json() == second.json()
    assert second.json()["docs"] == [{"key": "/works/OL1W", "title": "Dune"}]
    assert solr.call_count == 1


@pytest.mark.parametrize("other", [{"q": "dun"}, {"limit": 0}, {"language": "fre"}, {"has_fulltext": "true"}])
def test_a_different_search_is_not_answered_from_the_cache(fastapi_client, solr, other):
    search(fastapi_client)
    search(fastapi_client, **other)
    assert solr.call_count == 2


def test_print_disabled_patrons_do_not_share_the_readable_filter(fastapi_client, solr):
    search(fastapi_client, has_fulltext="true")
    with patch("openlibrary.plugins.worksearch.schemes.works.get_fulltext_min", return_value="printdisabled"):
        search(fastapi_client, has_fulltext="true")
    assert solr.call_count == 2


def test_other_api_requests_are_always_fresh(fastapi_client, solr):
    for _ in range(2):
        search(fastapi_client, suggest="false")
    assert solr.call_count == 2


@pytest.mark.parametrize("answer", [solr_answer(0), solr_answer(partialResults=True), solr_answer(status=500), None])
def test_empty_partial_and_failed_answers_are_not_cached(fastapi_client, solr, answer):
    solr.side_effect = [answer, solr_answer()]
    # A failed search may raise through the test client.
    with contextlib.suppress(Exception):
        search(fastapi_client)
    assert search(fastapi_client).json()["numFound"] == 1
    assert solr.call_count == 2
