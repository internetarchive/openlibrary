import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import web

from openlibrary.plugins.worksearch import code
from openlibrary.plugins.worksearch.code import (
    SearchResponse,
    _prepare_solr_query_params,
    get_doc,
    process_facet,
)
from openlibrary.plugins.worksearch.schemes.works import WorkSearchScheme
from openlibrary.utils.request_context import RequestContextVars, req_context
from openlibrary.utils.request_context import site as site_context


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


def test_process_facet_language_missing_bucket_becomes_no_language():
    """Solr's facet.missing bucket arrives with a None value."""
    facets = [("eng", 100), (None, 8), ("fre", 5)]
    names = {"/languages/eng": "English", "/languages/fre": "French"}
    with patch.object(code, "get_language_name", lambda key, lang: names[key]):
        result = _with_req_context(lambda: list(process_facet("language", facets)))
    assert result == [
        ("eng", "English", 100),
        ("none", "No language", 8),
        ("fre", "French", 5),
    ]


def test_process_facet_missing_bucket_ignored_for_other_fields():
    assert list(process_facet("subject_facet", [("Fiction", 3), (None, 9)])) == [("Fiction", "Fiction", 3)]


def test_process_facet_language_missing_bucket_with_zero_count_is_skipped():
    assert list(process_facet("language", [(None, 0)])) == []


def test_prepare_solr_query_params_no_language_filters_to_works_without_language():
    params, _ = _prepare_solr_query_params(WorkSearchScheme(), {"q": "craigslist", "language": ["none"]})
    fqs = [v for k, v in params if k == "fq"]
    assert "-language:[* TO *]" in fqs
    assert 'language:"none"' not in fqs


def test_prepare_solr_query_params_no_language_wins_over_real_languages():
    """ "No language" is exclusive; a hand-edited URL mixing it with real languages must not AND them."""
    params, _ = _prepare_solr_query_params(WorkSearchScheme(), {"q": "x", "language": ["eng", "none"]})
    fqs = [v for k, v in params if k == "fq"]
    assert "-language:[* TO *]" in fqs
    assert not any("eng" in fq for fq in fqs)


def test_prepare_solr_query_params_no_language_mirrored_into_editions_fq():
    editions_fq = _editions_fq_for({"q": "x", "language": ["none"]})
    assert "(*:* -language:[* TO *])" in editions_fq


def test_prepare_solr_query_params_missing_facet_option():
    params, _ = _prepare_solr_query_params(WorkSearchScheme(), {"q": "x"}, facet=[{"name": "language", "missing": "true"}])
    assert ("facet.field", "language") in params
    assert ("f.language.facet.missing", "true") in params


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


def _with_req_context(fn):
    """Run `fn` with a req_context set (the readable-count query reads
    solr_editions off it)."""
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
        return fn()
    finally:
        req_context.reset(token)


def test_rewrite_list_query_for_missing_list():
    mock_site = MagicMock()
    mock_site.get.return_value = None
    site_token = site_context.set(mock_site)

    try:
        with (
            patch("web.ctx") as mock_ctx,
            patch(
                "openlibrary.plugins.worksearch.code.cache.memcache_memoize",
                side_effect=lambda func, *args, **kwargs: func,
            ),
        ):
            mock_ctx.__contains__ = lambda self, key: key == "env"

            params = {}
            result = code.rewrite_list_query(
                "/lists/OL999999999L",
                page=1,
                offset=0,
                limit=100,
                params=params,
            )

        assert result == ("*:*", 1, 0, 100)
        assert params["fq"] == ["-key:*"]
    finally:
        site_context.reset(site_token)


class TestRunWorkSearch:
    """_run_work_search_async: the readable count's Solr query runs alongside
    the main search, and the count matches what the old sequential code gave."""

    @staticmethod
    def _fake_solr(num_found: int, readable_num_found: int, calls: list):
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
                patch.object(code, "add_availability_async", side_effect=lambda items: items),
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


def _stub_search_web_input(monkeypatch):
    """search.GET() reads web.input() for the page's params, the nav and the layout."""

    def fake_input(**defaults):
        values = dict(defaults)
        values["q"] = "hello"
        return web.storage(**values)

    monkeypatch.setattr(code.web, "input", fake_input)
    for key, value in {"path": "/search", "readable_path": "/search", "env": {"HTTP_COOKIE": "", "QUERY_STRING": "q=hello", "REQUEST_METHOD": "GET"}}.items():
        monkeypatch.setattr(web.ctx, key, value, raising=False)
    site_context.set(SimpleNamespace(get_user=lambda: None))


class TestSearchAvailabilityPreparedInPython:
    """Regression coverage for openlibrary#13419 subtask 5: the search page used to call
    add_availability() itself, mid-render, for every results page -- an outbound network
    call from template rendering (the same class of bug the LoanStatus groundtruth
    fallback removal fixes for /works and /books). search.GET() must batch-augment
    availability in Python before the page renders and hand it an already-prepared
    `works` list instead of the raw get_doc function."""

    def test_add_availability_runs_in_python_before_render_with_prepared_works(self, monkeypatch):
        _stub_search_web_input(monkeypatch)
        solr_doc = {
            "key": "/works/OL1W",
            "title": "Test Book",
            "edition_count": 1,
            "ia": ["testbook"],
        }
        search_response = SearchResponse(facet_counts={}, sort="", docs=[solr_doc], num_found=0, solr_select="")

        call_order = []
        render_calls = []

        def fake_add_availability(items):
            call_order.append("add_availability")
            return items

        def fake_render_work_search_body(data):
            call_order.append("render")
            render_calls.append(data)
            return "rendered"

        def run():
            with (
                patch.object(code, "run_solr_query_async", return_value=search_response),
                patch.object(code, "add_availability_async", side_effect=fake_add_availability) as mock_add_availability,
            ):
                monkeypatch.setattr(code, "render_work_search_body", fake_render_work_search_body)
                return code.search().GET(), mock_add_availability

        result, mock_add_availability = _with_req_context(run)

        assert str(result) == "rendered"
        # add_availability ran exactly once, before the page renders --
        # not per-item inside the template's own render pass.
        assert call_order == ["add_availability", "render"]
        mock_add_availability.assert_called_once()

        (availability_items,) = mock_add_availability.call_args[0]
        assert len(availability_items) == 1
        assert availability_items[0]["key"] == "/works/OL1W"

        # The page takes the already-get_doc()-mapped, already-availability-augmented
        # `works` list, not the raw `get_doc` function.
        (page_data,) = render_calls
        assert page_data.works == [get_doc(solr_doc)]
        assert page_data.works is not get_doc
