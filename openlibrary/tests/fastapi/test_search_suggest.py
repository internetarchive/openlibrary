"""/search.json?suggest=true shares Solr's answers between people typing the same letters."""

import asyncio
import contextlib
import os
from unittest.mock import patch

import httpx2
import pytest

from openlibrary.core import async_cache
from openlibrary.plugins.worksearch import search as worksearch_search
from openlibrary.utils.request_context import create_context_for_script, req_context


def solr_answer(num_found=1, status=200, title="Dune", **header):
    docs = [{"key": "/works/OL1W", "title": title}] if num_found else []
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


def suggestion_keys():
    async def scan():
        return [key async for key in async_cache.cache.scan("solr-suggestion:*")]

    return asyncio.run(scan())


def test_made_up_searches_cannot_grow_the_cache(fastapi_client, solr, monkeypatch):
    monkeypatch.setattr(worksearch_search, "SUGGESTION_CACHE_SLOTS", 4)
    for i in range(40):
        search(fastapi_client, q=f"made up {i}")
    assert solr.call_count == 40
    assert 0 < len(suggestion_keys()) <= 4


def test_searches_sharing_a_slot_never_get_each_others_answer(fastapi_client, solr, monkeypatch):
    monkeypatch.setattr(worksearch_search, "SUGGESTION_CACHE_SLOTS", 1)
    solr.side_effect = [solr_answer(title="Dune"), solr_answer(title="Emma"), solr_answer(title="Dune")]
    titles = [search(fastapi_client, q=q).json()["docs"][0]["title"] for q in ("dune", "emma", "emma", "dune")]
    assert titles == ["Dune", "Emma", "Emma", "Dune"]
    assert solr.call_count == 3


def test_searches_sharing_one_slot_are_both_cached(fastapi_client, solr, monkeypatch):
    slots = iter([["solr-suggestion:1", "solr-suggestion:2"], ["solr-suggestion:1", "solr-suggestion:3"]] * 2)
    monkeypatch.setattr(worksearch_search, "suggestion_cache_keys", lambda query_hash: next(slots))
    for q in ("dune", "emma", "dune", "emma"):
        search(fastapi_client, q=q)
    assert solr.call_count == 2


def test_oversized_answers_are_returned_but_not_cached(fastapi_client, solr):
    # Random, so that it stays oversized once compressed.
    title = os.urandom(worksearch_search.SUGGESTION_CACHE_MAX_BYTES).hex()
    solr.side_effect = lambda *_: solr_answer(title=title)
    for _ in range(2):
        assert search(fastapi_client).json()["docs"][0]["title"] == title
    assert solr.call_count == 2
    assert suggestion_keys() == []


def test_every_process_sends_the_fields_in_the_same_order(fastapi_client, solr):
    with patch("openlibrary.plugins.worksearch.schemes.works.convert_iso_to_marc", return_value="eng"):
        search(fastapi_client, fields="title,key,language,ia,cover_i,editions")
    params = dict(solr.call_args.args[1])
    for name in ("fl", "editions.fl"):
        fields = params[name].split(",")
        assert len(fields) > 1
        assert fields == sorted(fields)
