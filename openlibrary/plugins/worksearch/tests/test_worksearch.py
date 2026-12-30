import asyncio
import json
from unittest.mock import patch

import httpx2
import pytest
import web

from openlibrary.plugins.worksearch import code
from openlibrary.plugins.worksearch.code import (
    SearchResponse,
    _prepare_solr_query_params,
    _process_solr_response_and_enrich,
    get_doc,
    process_facet,
)
from openlibrary.plugins.worksearch.schemes.works import WorkSearchScheme
from openlibrary.utils.request_context import RequestContextVars, req_context


def test_process_facet():
    facets = [("false", 46), ("true", 2)]
    assert list(process_facet("has_fulltext", facets)) == [
        ("true", "yes", 2),
        ("false", "no", 46),
    ]


def test_get_doc():
    doc = get_doc(
        {
            "author_key": ["OL218224A"],
            "author_name": ["Alan Freedman"],
            "cover_edition_key": "OL1111795M",
            "cover_i": 6426606,
            "cover_width": 301,
            "cover_height": 500,
            "edition_count": 14,
            "first_publish_year": 1981,
            "has_fulltext": True,
            "ebook_access": "borrowable",
            "ia": ["computerglossary00free"],
            "key": "/works/OL1820355W",
            "lending_edition_s": "OL1111795M",
            "public_scan_b": False,
            "title": "The computer glossary",
            "ratings_average": None,
            "ratings_count": None,
            "want_to_read_count": None,
        }
    )
    assert doc == web.storage(
        {
            "key": "/works/OL1820355W",
            "title": "The computer glossary",
            "url": "/works/OL1820355W/The_computer_glossary",
            "edition_count": 14,
            "ia": ["computerglossary00free"],
            "collections": [],
            "has_fulltext": True,
            "ebook_access": "borrowable",
            "public_scan": False,
            "lending_edition": "OL1111795M",
            "lending_identifier": None,
            "authors": [
                web.storage(
                    {
                        "key": "OL218224A",
                        "name": "Alan Freedman",
                        "url": "/authors/OL218224A/Alan_Freedman",
                        "birth_date": None,
                        "death_date": None,
                    }
                )
            ],
            "first_publish_year": 1981,
            "first_edition": None,
            "subtitle": None,
            "cover_edition_key": "OL1111795M",
            "cover_i": 6426606,
            "cover_width": 301,
            "cover_height": 500,
            "languages": [],
            "id_project_gutenberg": [],
            "id_project_runeberg": [],
            "id_librivox": [],
            "id_standard_ebooks": [],
            "id_openstax": [],
            "id_cita_press": [],
            "id_wikisource": [],
            "editions": [],
            "ratings_average": None,
            "ratings_count": None,
            "want_to_read_count": None,
            "series": [],
        }
    )


def test_prepare_solr_query_params_first_publish_year_string():
    """Test to check that when we have a facet value as a string it is converted to a list properly"""
    scheme = WorkSearchScheme()
    param = {"first_publish_year": "1997"}
    params, fields = _prepare_solr_query_params(scheme, param)

    param2 = {"first_publish_year": ["1997"]}
    params2, fields2 = _prepare_solr_query_params(scheme, param2)
    assert params == params2
    assert fields == fields2
    # Check that the fq param for first_publish_year is correctly added
    fq_params = [p for p in params if p[0] == "fq"]
    assert ("fq", 'first_publish_year:"1997"') in fq_params


def _editions_fq_for(param: dict) -> list[str]:
    """Run a Solr-editions query for `param` and return its editions.fq clauses.

    Sets req_context because the has_fulltext facet_rewrite resolves
    get_fulltext_min() off it; requesting the `editions` field opts the query
    into the block-join path that builds editions.fq. convert_iso_to_marc is
    stubbed since it reaches for the `site` ContextVar (irrelevant here)."""
    token = req_context.set(
        RequestContextVars(
            x_forwarded_for=None,
            user_agent=None,
            lang="en",
            solr_editions=True,
            print_disabled=False,
        )
    )
    try:
        scheme = WorkSearchScheme(solr_editions=True)
        with patch(
            "openlibrary.plugins.worksearch.schemes.works.convert_iso_to_marc",
            return_value="eng",
        ):
            params, _ = _prepare_solr_query_params(scheme, param, fields="key,editions")
    finally:
        req_context.reset(token)
    return [v for k, v in params if k == "editions.fq"]


def test_prepare_solr_query_params_borrowable_editions_fq_anchors_negation():
    """ "Borrowable Only" maps to has_fulltext=true + public_scan=false, the
    latter rewriting to a negated `-ebook_access:public`. A bare pure-negative
    clause matches nothing inside the block-join `filters=$editions.fq` local
    param (no top-level `*:*` fixup), which made the filter return zero results.
    It must be anchored as `(*:* -ebook_access:public)`."""
    editions_fq = _editions_fq_for({"q": "harry potter", "has_fulltext": "true", "public_scan": "false"})
    assert "(*:* -ebook_access:public)" in editions_fq
    # The unanchored form (the bug) must never be emitted.
    assert "-ebook_access:public" not in editions_fq


def test_prepare_solr_query_params_open_access_editions_fq_positive_unwrapped():
    """A positive availability clause ("Free to read now" → public_scan=true →
    ebook_access:public) must pass through to editions.fq unwrapped — the
    negation guard should only touch negated clauses."""
    editions_fq = _editions_fq_for({"q": "harry potter", "public_scan": "true"})
    assert "ebook_access:public" in editions_fq
    assert "(*:* -ebook_access:public)" not in editions_fq


def test_prepare_solr_query_params_multiple_languages_or_into_single_fq():
    """Multiple selected languages are additive: a work in *any* of them should
    match, so they must be OR-ed into one fq. Emitting one fq per value AND-s
    them (Solr ANDs separate fqs), which would require a work to be in every
    selected language at once."""
    scheme = WorkSearchScheme()
    params, _ = _prepare_solr_query_params(scheme, {"q": "1984", "language": ["eng", "spa"]})
    fqs = [v for k, v in params if k == "fq"]
    assert 'language:("eng" OR "spa")' in fqs
    # Never emitted as two separate (AND-ed) clauses.
    assert 'language:"eng"' not in fqs
    assert 'language:"spa"' not in fqs


def test_prepare_solr_query_params_language_mirrored_into_editions_fq():
    """The language constraint must reach editions.fq so a work matches only
    when the *same edition* is in a selected language. Without this, "English"
    + "Borrowable" could match a work through a Chinese borrowable edition —
    the cross-edition leak this filtering fixes. The OR-clause keeps the field
    name first so the editions.fq `split(":", 1)` still resolves `language`."""
    editions_fq = _editions_fq_for({"q": "1984", "language": ["eng", "spa"]})
    assert 'language:("eng" OR "spa")' in editions_fq


@pytest.mark.parametrize(
    "param",
    [
        # /search passes only the params in the URL, and web.input gives a lone value as a string.
        {"q": "tolkien", "author_facet": "OL26320A"},
        # /search.json passes every field, so author_key is present too, as an empty list.
        {"q": "tolkien", "author_key": [], "author_facet": ["OL26320A"]},
    ],
    ids=["search-page", "search-json"],
)
def test_prepare_solr_query_params_author_facet_filters_by_author_key(param):
    """author_facet is an alias for author_key. Reading the value after renaming the
    field raised a KeyError on /search and silently dropped the filter on /search.json."""
    params, _ = _prepare_solr_query_params(WorkSearchScheme(), param)
    fqs = [v for k, v in params if k == "fq"]
    assert 'author_key:"OL26320A"' in fqs


@pytest.mark.parametrize(
    ("work_keys", "fq"),
    [
        (["/works/OL1W", "/works/OL2W"], "{!terms f=key}/works/OL1W,/works/OL2W"),
        ([], "-key:*"),
    ],
)
def test_rewrite_list_query(monkeypatch, work_keys, fq):
    async def get_work_keys_async(key, offset, limit):
        assert (key, offset, limit) == ("/people/a/lists/OL1L", 20, 10)
        return work_keys

    monkeypatch.setattr("openlibrary.core.lists.model.get_work_keys_async", get_work_keys_async)
    params = {"fq": "ebook_access:public"}
    assert asyncio.run(code.rewrite_list_query("/people/a/lists/OL1L", page=3, offset=20, limit=10, params=params)) == ("*:*", 1, 0, 10)
    assert params["fq"] == ["ebook_access:public", fq]


class TestRunWorkSearch:
    """_run_work_search_async: the readable count's Solr query runs alongside
    the main search, and the count matches what the old sequential code gave."""

    @staticmethod
    def _fake_solr(num_found: int, readable_num_found: int | None, calls: list):
        both_started = asyncio.Event()

        async def fake_run_solr_query_async(scheme, param, **kwargs):
            calls.append((param, kwargs))
            if len(calls) == 2:
                both_started.set()
            # Each query waits for the other to start: this only finishes if they run concurrently.
            await asyncio.wait_for(both_started.wait(), timeout=1)
            if kwargs["rows"] == 0:
                return SearchResponse(facet_counts=None, sort="", docs=[], num_found=readable_num_found, solr_select="")
            return SearchResponse(facet_counts=None, sort="", docs=[], num_found=num_found, solr_select="")

        return fake_run_solr_query_async

    @staticmethod
    async def _run(param: dict, fake_solr):
        token = req_context.set(RequestContextVars(x_forwarded_for=None, user_agent=None, lang="en", solr_editions=True, print_disabled=False))
        try:
            with (
                patch.object(code, "run_solr_query_async", side_effect=fake_solr),
            ):
                return await code._run_work_search_async(param, rows=20, page=1, sort=None, solr_internals_params=None)
        finally:
            req_context.reset(token)

    @pytest.mark.asyncio
    async def test_counts_readable_alongside_main_query(self):
        calls: list = []
        resp, works, readable_count = await self._run({"q": "harry potter", "public_scan": "true"}, self._fake_solr(100, 42, calls))
        assert (resp.num_found, works, readable_count) == (100, [], 42)
        assert len(calls) == 2
        readable_param, readable_kwargs = next(c for c in calls if c[1]["rows"] == 0)
        assert readable_param == {"q": "harry potter", "has_fulltext": "true"}
        assert readable_kwargs["request_label"] == "BOOK_SEARCH_READABLE_COUNT"

    @pytest.mark.asyncio
    async def test_reuses_main_count_when_already_readable(self):
        calls: list = []

        async def fake_solr(scheme, param, **kwargs):
            calls.append((param, kwargs))
            return SearchResponse(facet_counts=None, sort="", docs=[], num_found=123, solr_select="")

        _, _, readable_count = await self._run({"q": "harry potter", "has_fulltext": "true"}, fake_solr)
        assert readable_count == 123
        assert len(calls) == 1  # no separate count query

    @pytest.mark.asyncio
    async def test_no_readable_count_when_no_results(self):
        _, _, readable_count = await self._run({"q": "zzzz"}, self._fake_solr(0, 0, []))
        assert readable_count is None

    @pytest.mark.asyncio
    async def test_no_readable_count_when_count_query_fails(self):
        _, _, readable_count = await self._run({"q": "harry potter"}, self._fake_solr(100, None, []))
        assert readable_count is None


class TestWorksByAuthor:
    @pytest.mark.asyncio
    async def test_availability_comes_from_solr_without_asking_archive_org(self):
        docs = [
            {
                "key": "/works/OL1W",
                "title": "Edition match",
                "edition_count": 1,
                "ia": ["work-ia"],
                "ebook_access": "borrowable",
                "editions": {"docs": [{"key": "/books/OL1M", "ia": ["ed-ia"], "ebook_access": "public"}]},
            },
            {"key": "/works/OL2W", "title": "Work only", "edition_count": 1, "ia": ["other-ia"], "ebook_access": "borrowable"},
            {"key": "/works/OL3W", "title": "Not scanned", "edition_count": 1},
        ]
        solr_response = SearchResponse(facet_counts=None, sort="", docs=docs, num_found=3, solr_select="")
        with (
            patch.object(code, "run_solr_query_async", return_value=solr_response),
            patch("openlibrary.core.lending.get_availability_async", side_effect=AssertionError("asked the availability service")),
        ):
            result = await code.works_by_author_async("OL1A")

        with_edition, work_only, unscanned = result.docs
        edition_availability = with_edition["editions"][0]["availability"]
        assert edition_availability["status"] == "open"
        assert edition_availability["from_ebook_access"]
        assert work_only["availability"]["status"] == "borrow_available"
        assert work_only["availability"]["from_ebook_access"]
        assert "availability" not in unscanned


@pytest.mark.parametrize(("headers", "engine"), [({"Server": "minisolr/0.1.0"}, "minisolr/0.1.0"), ({}, "solr")])
def test_search_response_names_the_engine_that_answered(headers, engine):
    response = httpx2.Response(200, headers=headers, json={"response": {"numFound": 0, "docs": []}})
    result = _process_solr_response_and_enrich(response, response.json(), WorkSearchScheme(), [], None, "http://solr/select", 0.1)
    assert result.engine == engine


class TestMatchingEditions:
    """A search for `editions` asks Solr for the works, then for the best edition of all of them at once."""

    WORKS = (
        {"key": "/works/OL1W", "title": "One"},
        {"key": "/works/OL2W", "title": "Two"},
    )

    def search(self, *solr_results: dict | None, param: dict | None = None, fields: str = "key,title,editions"):
        """Run a search against these Solr answers, in order. Returns the response and the params of each request."""
        requests = []

        async def fake_solr(_url, params):
            requests.append(params)
            result = solr_results[len(requests) - 1]
            return None if result is None else httpx2.Response(200, content=json.dumps(result))

        with (
            patch.object(code, "solr_select_url", "http://solr/select", create=True),
            patch.object(code, "execute_solr_query_async", fake_solr),
            patch("openlibrary.plugins.worksearch.schemes.works.convert_iso_to_marc", return_value="eng"),
        ):
            response = asyncio.run(code.run_solr_query_async(WorkSearchScheme(lang="en"), param or {"q": "tolkien"}, fields=fields))
        return response, requests

    def works_result(self) -> dict:
        return {"response": {"numFound": 2, "docs": [dict(work) for work in self.WORKS]}}

    def editions_result(self, **editions: str) -> dict:
        groups = [{"groupValue": f"/works/{work}", "doclist": {"numFound": 3, "start": 0, "docs": [{"key": f"/books/{ed}"}]}} for work, ed in editions.items()]
        return {"grouped": {"_root_": {"matches": 9, "groups": groups}}}

    def test_attaches_editions_by_work_key(self):
        response, requests = self.search(self.works_result(), self.editions_result(OL2W="OL20M", OL1W="OL10M"))
        assert [(doc["key"], doc["editions"]["docs"]) for doc in response.docs] == [
            ("/works/OL1W", [{"key": "/books/OL10M"}]),
            ("/works/OL2W", [{"key": "/books/OL20M"}]),
        ]
        assert len(requests) == 2
        edition_params = dict(requests[1])
        assert edition_params["workKeys"] == "/works/OL1W,/works/OL2W"
        # Solr returns only 10 groups unless told otherwise
        assert edition_params["rows"] == 2
        assert edition_params["ol.label"] == "EDITION_MATCH"

    def test_work_without_matching_edition_gets_empty_editions(self):
        response, _ = self.search(self.works_result(), self.editions_result(OL2W="OL20M"))
        assert response.docs[0]["editions"]["numFound"] == 0
        assert response.docs[0]["editions"]["docs"] == []

    @pytest.mark.parametrize("failure", [None, {"error": {"msg": "boom", "code": 500}}], ids=["no answer", "solr error"])
    def test_works_survive_a_failed_edition_query(self, failure, caplog):
        response, _ = self.search(self.works_result(), failure)
        assert response.error is None
        assert [doc["editions"]["docs"] for doc in response.docs] == [[], []]
        assert "Failed to fetch the matching editions of 2 works" in caplog.text

    def test_filters_and_sort_reach_the_edition_query(self):
        _, requests = self.search(self.works_result(), self.editions_result(), param={"q": "tolkien", "language": ["fre"], "editions.sort": "new"})
        assert ("fq", 'language:"fre"') in requests[1]
        assert ("fq", "type:edition") in requests[1]
        assert ("group.sort", "publish_year desc") in requests[1]

    def test_work_query_only_gets_the_edition_params_it_refers_to(self):
        response, requests = self.search(self.works_result(), self.editions_result(), param={"q": "tolkien", "language": ["fre"], "editions.sort": "new"})
        assert "filters=$editions.fq" in dict(requests[0])["q"]
        assert {name for name, _ in requests[0] if name.startswith("editions.")} == {"editions.fq"}
        assert "editions.group" not in response.solr_select

    def test_key_is_fetched_even_when_not_requested(self):
        _, requests = self.search(self.works_result(), self.editions_result(), fields="title,editions")
        assert set(dict(requests[0])["fl"].split(",")) == {"key", "title"}

    @pytest.mark.parametrize(
        ("fields", "result"),
        [
            ("key,title", {"response": {"numFound": 1, "docs": [{"key": "/works/OL1W"}]}}),
            ("key,editions", {"response": {"numFound": 5, "docs": []}}),
            ("key,editions", None),
        ],
        ids=["editions not requested", "no works", "work query failed"],
    )
    def test_no_edition_query_when_not_needed(self, fields, result):
        _, requests = self.search(result, fields=fields)
        assert len(requests) == 1
