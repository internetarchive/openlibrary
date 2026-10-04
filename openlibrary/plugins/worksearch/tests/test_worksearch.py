import asyncio
from unittest.mock import patch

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


def _spellcheck_q(param: dict) -> str | None:
    """Return the `spellcheck.q` param OL would send for `param`, if any."""
    params, _ = _prepare_solr_query_params(WorkSearchScheme(), param)
    values = [v for k, v in params if k == "spellcheck.q"]
    assert len(values) <= 1, "spellcheck.q must not be sent more than once"
    return values[0] if values else None


def test_prepare_solr_query_params_spellcheck_q_is_raw_user_query():
    """The spellchecker must be handed the raw free-text query.

    SpellCheckComponent falls back to parsing the raw `q` request param when
    `spellcheck.q` is absent, and OL's `q` is an edismax local-param wrapper
    full of OL's own field names. Spellchecking that produced corrections for
    `lccn`, `chapter`, `subject`, ... rather than anything the user typed."""
    assert _spellcheck_q({"q": "harry potter"}) == "harry potter"
    # Raw, i.e. not the luqum-processed/escaped form OL builds `q` from.
    assert _spellcheck_q({"q": "the hobbit's tale"}) == "the hobbit's tale"


def test_prepare_solr_query_params_spellcheck_q_excludes_structured_terms():
    """`spellcheck.q` must carry only the free-text part, never `userWorkQuery`.

    `userWorkQuery` merges free text with structured clauses, so reusing it
    would feed `author_name` / `author_alternative_name` back in as
    spellcheck candidates -- the same class of bug as spellchecking `q`."""
    params, _ = _prepare_solr_query_params(WorkSearchScheme(), {"q": "tolkien ring", "author": "J. R. R."})
    d = dict(params)
    assert d["spellcheck.q"] == "tolkien ring"
    # The structured terms are still in the search query, just not spellchecked.
    assert "author_name" in d["userWorkQuery"]
    assert "author_name" not in d["spellcheck.q"]


def test_prepare_solr_query_params_no_spellcheck_q_without_free_text():
    """Searches with no free-text query (author/isbn/subject browse) must not
    ask for spellchecking at all. With no `spellcheck.q` to send, the checker
    would fall back to the edismax wrapper in `q` and "correct" OL's field
    names on every browse."""
    scheme = WorkSearchScheme()
    assert _spellcheck_q({"author": "Tolkien"}) is None
    assert _spellcheck_q({"isbn": "9780261102217"}) is None
    assert _spellcheck_q({}) is None
    for param in ({"author": "Tolkien"}, {"isbn": "9780261102217"}, {}):
        params, _ = _prepare_solr_query_params(scheme, param)
        assert not [k for k, _ in params if k.startswith("spellcheck")]


def test_prepare_solr_query_params_normal_q_unchanged_by_spellcheck_q():
    """Adding spellcheck.q must not perturb the actual search: `q` stays the
    edismax wrapper and `userWorkQuery` still carries the processed text."""
    params, _ = _prepare_solr_query_params(WorkSearchScheme(), {"q": "harry potter"})
    d = dict(params)
    assert "{!edismax" in d["q"]
    assert d["userWorkQuery"] == "harry potter"
    # Spellcheck is requested as before, plus the new spellcheck.q.
    assert d["spellcheck"] == "true"
    assert d["spellcheck.count"] == 10
    assert d["spellcheck.q"] == "harry potter"


def _solr_result(**extra) -> dict:
    """A minimal but realistic Solr /select payload, with optional extras merged in."""
    result = {
        "responseHeader": {"status": 0, "QTime": 3},
        "response": {
            "numFound": 2,
            "start": 0,
            "numFoundExact": True,
            "docs": [
                {"key": "/works/OL1W", "title": "Test Book", "edition_count": 3},
                {"key": "/works/OL2W", "title": "Other Book", "edition_count": 1},
            ],
        },
        "highlighting": {"OL1W": {"title": ["<em>Test</em> Book"]}},
        # Solr returns facet_fields as a flat [val, count, ...] array. A neutral
        # field is used so this stays independent of get_language_name/req_context.
        "facet_counts": {"facet_fields": {"subject": ["science", 2]}},
    }
    result.update(extra)
    return result


def _response(**extra) -> SearchResponse:
    """Parse `_solr_result(**extra)` through the real from_solr_result entry point."""
    return SearchResponse.from_solr_result(_solr_result(**extra), sort="", solr_select="/select", time=0.01)


def test_spellcheck_absent_leaves_response_untouched():
    """A Solr response with no `spellcheck` section must behave exactly as before.

    Every pre-existing field is asserted here, so the Phase 2 addition cannot
    quietly change what callers read."""
    result = _response()
    assert result.spellcheck is None

    # Pre-existing fields are unchanged.
    assert result.num_found == 2
    assert result.num_found_exact is True
    assert len(result.docs) == 2
    assert result.docs[0]["title"] == "Test Book"
    assert result.sort == ""
    assert result.spellcheck is None
    assert result.highlighting == {"OL1W": {"title": ["<em>Test</em> Book"]}}
    assert result.facet_counts == {"subject": [("science", "science", 2)]}
    assert result.error is None
    assert result.time == 0.01
    # raw_resp keeps the whole Solr payload, spellcheck section included.
    assert result.raw_resp == _solr_result()


def test_spellcheck_suggestion_is_preserved():
    """A single correction is preserved, including the token it corrects.

    This is the flat shape Solr sends by default, as captured from a live
    OL-shaped Solr index in Phase 1.
    """
    result = _response(
        spellcheck={
            "suggestions": [
                "Nitrogenn",
                {
                    "numFound": 2,
                    "startOffset": 0,
                    "endOffset": 9,
                    "suggestion": [
                        {"word": "nitrogen", "freq": 1234},
                        {"word": "nitrogenio", "freq": 12},
                    ],
                },
            ]
        }
    )
    assert result.spellcheck is not None
    (suggestion,) = result.spellcheck.suggestions
    assert suggestion.original_token == "Nitrogenn"
    assert suggestion.suggestions == ["nitrogen", "nitrogenio"]
    assert suggestion.start_offset == 0
    assert suggestion.end_offset == 9
    # Nothing else about the search moved.
    assert result.num_found == 2
    assert len(result.docs) == 2


def test_spellcheck_multiple_suggestions_are_not_lost():
    """Several misspelled tokens and several corrections each are all kept.

    Also covers Solr's `extendedResults` shape, where corrections arrive as
    `{'word': ..., 'freq': ...}` objects with an explicit `originalToken`.
    """
    result = _response(
        spellcheck={
            "correctlySpelled": False,
            "suggestions": [
                "telivision",
                {
                    "originalToken": "telivision",
                    "startOffset": 0,
                    "endOffset": 10,
                    "origFreq": 7,
                    "suggestion": [
                        {"word": "television", "freq": 310},
                        {"word": "televise", "freq": 22},
                    ],
                },
                "bibliograpy",
                {
                    "originalToken": "bibliograpy",
                    "startOffset": 11,
                    "endOffset": 22,
                    "origFreq": 2,
                    "suggestion": [{"word": "bibliography", "freq": 88}],
                },
            ],
        }
    )
    spellcheck = result.spellcheck
    assert spellcheck is not None
    assert [s.original_token for s in spellcheck.suggestions] == ["telivision", "bibliograpy"]
    assert spellcheck.suggestions[0].suggestions == ["television", "televise"]
    assert spellcheck.suggestions[0].original_freq == 7
    assert spellcheck.suggestions[1].suggestions == ["bibliography"]
    assert spellcheck.suggestions[1].start_offset == 11
    assert spellcheck.correctly_spelled is False
    # The untouched payload is retained, so nothing is lost by parsing.
    assert spellcheck.raw["suggestions"][0] == "telivision"


def test_spellcheck_no_suggestions_creates_no_dym_state():
    """An empty spellcheck section must not look like a did-you-mean opportunity."""
    assert _response(spellcheck={"suggestions": []}).spellcheck is None
    assert _response(spellcheck={}).spellcheck is None
    assert _response(spellcheck={"correctlySpelled": True, "suggestions": []}).spellcheck is None
    # Results are still served normally.
    assert _response(spellcheck={"suggestions": []}).num_found == 2


def test_spellcheck_collations_are_preserved_when_present():
    """Collation data is parsed even though OL sets `spellcheck.collate=false`.

    If that config ever flips, the data still reaches the next phase.
    """
    result = _response(
        spellcheck={
            "suggestions": ["telivision", {"suggestion": [{"word": "television", "freq": 1}]}],
            "collations": [
                "television",
                {
                    "collationQuery": "television",
                    "hits": 5,
                    "misspellingsAndCorrections": [["telivision", "television"]],
                },
            ],
        }
    )
    (collation,) = result.spellcheck.collations
    assert collation.collation_query == "television"
    assert collation.hits == 5
    assert collation.misspellings_and_corrections == [["telivision", "television"]]


def test_spellcheck_does_not_change_search_result_set():
    """The central Phase 2 guarantee: the docs Solr returned are identical
    whether or not a spellcheck section rides along."""
    without = _response()
    with_spellcheck = _response(spellcheck={"suggestions": ["harry", {"suggestion": [{"word": "harry", "freq": 1}]}]})
    assert without.docs == with_spellcheck.docs
    assert without.num_found == with_spellcheck.num_found
    assert without.num_found_exact == with_spellcheck.num_found_exact
    assert without.highlighting == with_spellcheck.highlighting
    assert without.facet_counts == with_spellcheck.facet_counts
    # Only the parsed spellcheck data differs.
    assert with_spellcheck.spellcheck is not None
    assert without.spellcheck is None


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
