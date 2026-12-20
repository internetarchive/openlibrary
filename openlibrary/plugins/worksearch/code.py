from __future__ import annotations

import asyncio
import copy
import functools
import logging
import re
import time
import urllib
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from html import escape as html_escape
from math import ceil
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from unicodedata import normalize

import web
from luqum.exceptions import ParseError
from luqum.tree import SearchField
from markupsafe import Markup, escape

from infogami import config
from infogami.infobase.client import storify
from infogami.utils.view import public
from openlibrary.core.fulltext import is_passage_query
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.lending import add_availability_async
from openlibrary.core.models import Edition, ThingKey
from openlibrary.i18n import gettext as _
from openlibrary.plugins.openlibrary.processors import urlsafe
from openlibrary.plugins.upstream.utils import (
    get_coverstore_public_url,
    get_language_name,
    safeget,
    urlencode,
)
from openlibrary.plugins.worksearch.results import SearchResultRow, build_search_result_row
from openlibrary.plugins.worksearch.schemes.authors import AuthorSearchScheme
from openlibrary.plugins.worksearch.schemes.editions import EditionSearchScheme
from openlibrary.plugins.worksearch.schemes.works import (
    WorkSearchScheme,
)
from openlibrary.plugins.worksearch.search import execute_solr_query_async
from openlibrary.plugins.worksearch.sort_menu import SortMenu
from openlibrary.settings import get_settings
from openlibrary.solr.query_utils import fully_escape_query, luqum_parser, luqum_traverse
from openlibrary.utils.async_utils import async_bridge
from openlibrary.utils.isbn import normalize_isbn
from openlibrary.utils.request_context import get_request_lang, req_context, site
from openlibrary.utils.solr import SolrUnavailableError

if TYPE_CHECKING:
    from requests import Response

    from openlibrary.accounts.model import User
    from openlibrary.core.reading_state import ReadingState
    from openlibrary.fastapi.models import SolrInternalsParams
    from openlibrary.fastapi.search import SearchNav
    from openlibrary.fastapi.status import SearchStatus
    from openlibrary.plugins.worksearch.schemes import SearchScheme
    from openlibrary.solr.solr_types import SolrDocument
    from openlibrary.utils.solr import SolrRequestLabel

logger = logging.getLogger("openlibrary.worksearch")


OLID_URLS = {"A": "authors", "M": "books", "W": "works"}

re_isbn_field = re.compile(r"^\s*(?:isbn[:\s]*)?([-0-9X]{9,})\s*$", re.IGNORECASE)
re_olid = re.compile(r"^OL\d+([AMW])$")

plurals = {f + "s": f for f in ("publisher", "author")}

default_spellcheck_count = 10
if hasattr(config, "plugin_worksearch"):
    solr_select_url = config.plugin_worksearch.get("solr_base_url", "localhost") + "/select"

    default_spellcheck_count = config.plugin_worksearch.get("spellcheck_count", 10)


def compute_work_search_html_fields(sort: str | None, sfw: bool) -> list[str]:
    """
    Compute the Solr fields needed for rendering work search HTML.

    HTML require additional fields beyond the default search results to display
    rich metadata like edition counts, ratings, and availability. This function extends
    the base WorkSearchScheme fields with HTML-specific display fields.

    Base fields (from WorkSearchScheme.default_fetched_fields) include core metadata
    like title, author, and publish year needed for all work search results.

    :param sort: Sort string, checked for 'trending' to add trending fields
    :param sfw: Safe mode flag, adds subject field when True
    :return: List of Solr field names to fetch
    """
    extra_fields = {
        "editions",
        "providers",
        "ratings_average",
        "ratings_count",
        "want_to_read_count",
    }
    if sort and "trending" in sort:
        extra_fields.add("trending_*")

    fields = WorkSearchScheme.default_fetched_fields | extra_fields

    if sfw:
        fields |= {"subject"}

    return list(fields)


@public
def get_facet_map() -> tuple[tuple[str, str]]:
    return (
        ("has_fulltext", _("eBook?")),
        ("language", _("Language")),
        ("author_key", _("Author")),
        ("subject_facet", _("Subjects")),
        ("first_publish_year", _("First published")),
        ("publisher_facet", _("Publisher")),
        ("person_facet", _("People")),
        ("place_facet", _("Places")),
        ("time_facet", _("Times")),
        ("public_scan_b", _("Classic eBooks")),
    )


# Server-side mirror of AVAILABILITY_TO_PARAMS in
# openlibrary/plugins/openlibrary/js/search-modal/constants.js. Keep in sync.
# The keys are the user-facing availability "value" the header modal and the
# search-page filter row use; the values are the Solr filter params they
# materialize as in the URL.
AVAILABILITY_TO_PARAMS: dict[str, dict[str, str]] = {
    "all": {},
    # "Readable Only" — readable without special access: ebook_access:[borrowable TO *]
    # via has_fulltext (public + borrowable).
    "readable": {"has_fulltext": "true"},
    # "Borrow online" — readable but not public: borrowable scans only.
    "borrowable": {"has_fulltext": "true", "public_scan": "false"},
    # "Free to read now" — public-domain / open-access scans (ebook_access:public).
    "open": {"public_scan": "true"},
}


def _param_first(param: dict, key: str) -> str:
    """web.input can give back either a string or list depending on the field's
    default. The availability params come in as scalar strings, but we
    defensively unwrap lists too so a future change to the input declaration
    doesn't silently break this comparison."""
    val = param.get(key)
    if isinstance(val, list):
        return val[0] if val else ""
    return "" if val is None else str(val)


@public
def get_active_availability(param: dict) -> str:
    """Return the availability value ('all'/'readable'/'borrowable'/'open')
    currently active for `param`. Mirrors availabilityFromParams() in
    search-modal/constants.js: check the more specific multi-param values
    first, fall back to 'all'."""

    def matches(expected: dict) -> bool:
        return all(_param_first(param, k) == v for k, v in expected.items())

    for value in ("borrowable", "readable", "open"):
        if matches(AVAILABILITY_TO_PARAMS[value]):
            return value
    return "all"


@public
def get_availability_label(value: str) -> str:
    """Translated label for an availability value, used in the search-results
    document title. Keep in sync with the label text in AVAILABILITY_OPTIONS
    (search-modal/constants.js)."""
    return {
        "all": _("All books"),
        "readable": _("Readable Only"),
        "borrowable": _("Borrow online"),
        "open": _("Free to read now"),
    }.get(value, value)


async def _get_readable_count_async(param: dict) -> int:
    """Count of the current search's results that are readable in-browser, for
    the "Readable Only" toggle sublabel on work_search.html. Mirrors the
    'readable' availability filter (has_fulltext=true) with a rows=0 query.

    Note we can't use the has_fulltext facet count here: has_fulltext is indexed
    as ebook_access > UNCLASSIFIED (includes printdisabled), but the toggle's
    filter is ebook_access:[borrowable TO *], so the facet would over-count.
    """
    readable_param = {k: v for k, v in param.items() if k != "public_scan"}
    readable_param["has_fulltext"] = "true"
    resp = await run_solr_query_async(
        WorkSearchScheme(solr_editions=req_context.get().solr_editions),
        readable_param,
        rows=0,
        spellcheck_count=0,
        fields=["key", "editions"],  # opt into the same edition block-join as /search
        facet=False,
        request_label="BOOK_SEARCH_READABLE_COUNT",
    )
    return resp.num_found


async def _run_work_search_async(
    param: dict,
    rows: int,
    page: int,
    sort: str | None,
    solr_internals_params: SolrInternalsParams | None,
) -> tuple[SearchResponse, list[web.storage], int | None]:
    """Run the /search page's Solr queries and availability lookup. The readable
    count only needs `param`, so it runs alongside the main query and the
    availability lookup that follows it, rather than after them."""

    async def search_with_availability() -> tuple[SearchResponse, list[web.storage]]:
        resp = await run_solr_query_async(
            WorkSearchScheme(solr_editions=req_context.get().solr_editions),
            param,
            rows=rows,
            page=page,
            sort=sort,
            spellcheck_count=3,
            fields=compute_work_search_html_fields(sort, req_context.get().sfw),
            facet=False,
            highlight=True,
            request_label="BOOK_SEARCH",
            solr_internals_params=solr_internals_params,
        )
        works = [get_doc(doc) for doc in resp.docs]
        await add_availability_async([(w.get("editions") or [None])[0] or w for w in works])
        return resp, works

    if get_active_availability(param) == "readable":
        resp, works = await search_with_availability()
        readable_count = resp.num_found  # the main query already counted it
    else:
        (resp, works), readable_count = await asyncio.gather(search_with_availability(), _get_readable_count_async(param))
    return resp, works, readable_count if resp.num_found else None


# Make public
public(get_request_lang)


async def get_solr_works_async(
    work_keys: set[str],
    fields: Iterable[str] | None = None,
    editions=False,
    request_label: SolrRequestLabel = "UNLABELLED",
) -> dict[str, web.storage]:
    from openlibrary.plugins.worksearch.search import get_solr

    # Avoid making query if no work keys provided
    if not work_keys:
        return cast(dict[str, web.storage], {})

    if not fields:
        fields = WorkSearchScheme.default_fetched_fields | {"editions", "providers"}

    if editions:
        # To get the top matching edition, need to do a proper query
        resp = await run_solr_query_async(
            WorkSearchScheme(solr_editions=editions),
            {"q": "*:*"},
            rows=len(work_keys),
            fields=list(fields),
            facet=False,
            request_label=request_label,
            extra_params=[
                # {!terms f=key} uses Solr's TermsQuery, which avoids the
                # maxBooleanClauses limit an OR-joined query hits at large key
                # counts. It's put in an fq (rather than q) to bypass user-query
                # processing, which would mangle the local-params syntax.
                ("fq", "{!terms f=key}" + ",".join(work_keys)),
            ],
        )
        return {
            # storify isn't typed properly, but basically recursively call web.storage
            doc["key"]: cast(web.storage, storify(doc))
            for doc in resp.docs
        }
    else:
        return {doc["key"]: doc for doc in await get_solr().get_many_async(work_keys, fields, request_label=request_label)}


# Create a sync wrapper for backward compatibility
get_solr_works = async_bridge.wrap(get_solr_works_async, "get_solr_works")


def read_author_facet(author_facet: str) -> tuple[str, str]:
    """
    >>> read_author_facet("OL26783A Leo Tolstoy")
    ('OL26783A', 'Leo Tolstoy')
    """
    key, name = author_facet.split(" ", 1)
    return key, name


def process_facet(field: str, facets: Iterable[tuple[str, int]]) -> tuple[str, str, int]:
    if field == "has_fulltext":
        counts = dict(facets)
        yield ("true", "yes", counts.get("true", 0))
        yield ("false", "no", counts.get("false", 0))
    else:
        for val, count in facets:
            if count == 0:
                continue
            if field == "author_key":
                key, name = read_author_facet(val)
                yield (key, name, count)
            elif field == "language":
                yield (
                    val,
                    get_language_name(f"/languages/{val}", req_context.get().lang or "en"),
                    count,
                )
            else:
                yield (val, val, count)


def process_facet_counts(
    facet_counts: dict[str, list],
) -> dict[str, tuple[str, str, int]]:
    for field, facets in facet_counts.items():
        if field == "author_facet":
            field = "author_key"
        yield field, list(process_facet(field, web.group(facets, 2)))


# Gates work_search.html's Search Inside band, mirroring the modal's gate.
public(is_passage_query)


@public
def get_remembered_layout():
    def read_query_string():
        return web.input(layout=None).get("layout")

    def read_cookie():
        if "LBL" in web.ctx.env.get("HTTP_COOKIE", ""):
            return web.cookies().get("LBL")

    if (qs_value := read_query_string()) is not None:
        return qs_value

    if (cookie_value := read_cookie()) is not None:
        return cookie_value

    return "details"


def _has_explicit_search_fields(query: str) -> bool:
    """Whether a raw user query contains explicit Solr field clauses.

    Returns True for a parse failure so callers never infer that malformed input
    is safe to spellcheck.
    """
    try:
        tree = luqum_parser(query)
    except ParseError:
        return True
    return any(isinstance(node, SearchField) for node, _ in luqum_traverse(tree))


def _prepare_solr_query_params(  # noqa: PLR0912
    scheme: SearchScheme,
    param: dict | None = None,
    rows=100,
    page=1,
    sort: str | None = None,
    spellcheck_count=None,
    offset=None,
    fields: str | list[str] | None = None,
    # Iterable items are either a bare field name or a
    # {"name": ..., "sort"/"limit": ...} spec -- see the isinstance checks below.
    facet: bool | Iterable[str | dict[str, Any]] = True,
    highlight: bool = False,
    allowed_filter_params: set[str] | None = None,
    extra_params: list[tuple[str, Any]] | None = None,
    request_label: SolrRequestLabel = "UNLABELLED",
    solr_internals_params: SolrInternalsParams | None = None,
) -> tuple[list[tuple[str, Any]], list[str]]:
    """
    :param param: dict of query parameters
    Prepares the list of parameters for a Solr query, encapsulating the business logic.
    """
    param = param or {}

    if not fields:
        fields = []
    elif isinstance(fields, str):
        fields = fields.split(",")

    # use page when offset is not specified
    if offset is None:
        offset = rows * (page - 1)

    params = [
        *(("fq", subquery) for subquery in scheme.universe),
        ("start", offset),
        ("rows", rows),
        ("ol.label", request_label),
        ("wt", param.get("wt", "json")),
    ] + (extra_params or [])

    # Callers (e.g. rewrite_list_query) may supply pre-built fq filters. These
    # bypass query processing, which would mangle local-params syntax such as
    # `{!terms f=key}`.
    fq_params = param.get("fq") or []
    if isinstance(fq_params, str):
        fq_params = [fq_params]
    params += [("fq", fq) for fq in fq_params]

    if spellcheck_count is None:
        spellcheck_count = default_spellcheck_count

    # Only request spellchecking for simple free text. A structured-only search
    # has no `spellcheck.q` to send, and a field-qualified query such as
    # `othelloo author:foobar` would make the checker suggest OL's field names.
    spellcheck_q = param.get("q")
    if spellcheck_q and _has_explicit_search_fields(spellcheck_q):
        spellcheck_q = None
    if spellcheck_count and spellcheck_q:
        params.append(("spellcheck", "true"))
        params.append(("spellcheck.count", spellcheck_count))

    facet_fields = scheme.facet_fields if isinstance(facet, bool) else facet
    if facet and facet_fields:
        params.append(("facet", "true"))
        for facet in facet_fields:  # noqa: PLR1704
            if isinstance(facet, str):
                params.append(("facet.field", facet))
            elif isinstance(facet, dict):
                params.append(("facet.field", facet["name"]))
                if "sort" in facet:
                    params.append((f"f.{facet['name']}.facet.sort", facet["sort"]))
                if "limit" in facet:
                    params.append((f"f.{facet['name']}.facet.limit", facet["limit"]))
            else:
                # Should never get here
                raise ValueError(f"Invalid facet type: {facet}")

    facet_params = (allowed_filter_params or set(scheme.facet_fields)) & set(param)
    for (field, value), rewrite in scheme.facet_rewrites.items():
        if param.get(field) == value:
            if field in facet_params:
                facet_params.remove(field)
            params.append(("fq", rewrite() if callable(rewrite) else rewrite))

    for field in facet_params:
        values = param[field]
        if field == "author_facet":
            field = "author_key"
        if isinstance(values, str):
            values = [values]
        non_empty = [val for val in values if val]
        if field == "language" and len(non_empty) > 1:
            # Multiple languages are additive: a work in any of the selected
            # languages should match. Emitting one fq per value would make Solr
            # AND them, requiring a work to be in every selected language at
            # once. Keep the field name first (language:("a" OR "b")) so
            # editions.fq rewriting, which splits on the first ':', still
            # resolves the field correctly.
            or_clause = " OR ".join(f'"{val}"' for val in non_empty)
            params.append(("fq", f"{field}:({or_clause})"))
        else:
            params += [("fq", f'{field}:"{val}"') for val in non_empty]

    # Many fields in solr use the convention of `*_facet` both
    # as a facet key and as the explicit search query key.
    # Examples being publisher_facet, subject_facet?
    # `author_key` & `author_facet` is an example of a mismatch that
    # breaks this rule. This code makes it so, if e.g. `author_facet` is used where
    # `author_key` is intended, both will be supported (and vis versa)
    # This "doubling up" has no real performance implication
    # but does fix cases where the search query is different than the facet names
    q = None
    if param.get("q"):
        q = scheme.process_user_query(param["q"])
        # Point the spellchecker at the raw free-text query instead of letting it
        # fall back to the assembled `q` param, which is an edismax local-param
        # wrapper. SpellCheckComponent parses the raw `q` as user text when
        # `spellcheck.q` is absent, which makes OL's own field names (`lccn`,
        # `chapter`, `subject`, ...) spellcheck candidates. Only the free-text
        # part is spellcheckable -- `userWorkQuery` also carries structured terms
        # like `author_name:(...)`, so it must not be used here.
        if spellcheck_count and spellcheck_q:
            params.append(("spellcheck.q", spellcheck_q))

    if params_q := scheme.build_q_from_params(param):
        q = f"{q} {params_q}" if q else params_q

    if q:
        solr_fields = set(fields or scheme.default_fetched_fields) - scheme.non_solr_fields
        if "editions" in solr_fields:
            solr_fields.remove("editions")
            solr_fields.add("editions:[subquery]")
        if ed_sort := param.get("editions.sort"):
            params.append(("editions.sort", EditionSearchScheme().process_user_sort(ed_sort)))
        params.append(("fl", ",".join(solr_fields)))
        params += scheme.q_to_solr_params(
            q,
            solr_fields,
            params,
            highlight=highlight,
            solr_internals_params=solr_internals_params,
        )

    if sort:
        params.append(("sort", scheme.process_user_sort(sort)))

    return params, fields


def _process_solr_response_and_enrich(
    response: Response | None,
    scheme: SearchScheme,
    fields: list[str],
    sort: str | None,
    url: str,
    duration: float,
) -> SearchResponse:
    """
    Processes the Solr response, enriches it, and returns a SearchResponse object.
    """
    solr_result = response.json() if response is not None else None

    if safeget(lambda: solr_result["response"]["docs"]):
        non_solr_fields = set(fields) & scheme.non_solr_fields
        if non_solr_fields:
            scheme.add_non_solr_fields(non_solr_fields, solr_result)

    return SearchResponse.from_solr_result(solr_result, sort, url, time=duration)


async def run_solr_query_async(
    scheme: SearchScheme,
    param: dict | None = None,
    rows=100,
    page=1,
    sort: str | None = None,
    spellcheck_count=None,
    offset=None,
    fields: str | list[str] | None = None,
    # Iterable items are either a bare field name or a
    # {"name": ..., "sort"/"limit": ...} spec -- see the isinstance checks below.
    facet: bool | Iterable[str | dict[str, Any]] = True,
    highlight: bool = False,
    allowed_filter_params: set[str] | None = None,
    extra_params: list[tuple[str, Any]] | None = None,
    request_label: SolrRequestLabel = "UNLABELLED",
    solr_internals_params: SolrInternalsParams | None = None,
) -> SearchResponse:
    """
    Builds and executes a synchronous Solr query.
    """
    params, fields = _prepare_solr_query_params(
        scheme,
        param,
        rows=rows,
        page=page,
        sort=sort,
        spellcheck_count=spellcheck_count,
        offset=offset,
        fields=fields,
        facet=facet,
        highlight=highlight,
        allowed_filter_params=allowed_filter_params,
        extra_params=extra_params,
        request_label=request_label,
        solr_internals_params=solr_internals_params,
    )

    url = f"{solr_select_url}?{urlencode(params)}"
    start_time = time.time()
    response = await execute_solr_query_async(solr_select_url, params)
    end_time = time.time()
    duration = end_time - start_time

    return _process_solr_response_and_enrich(response, scheme, fields, sort, url, duration)


run_solr_query = async_bridge.wrap(run_solr_query_async)


@functools.cache
def load_stopwords(lang: str = "en") -> set[str]:
    """
    Load stop words for a given language
    """
    try:
        with Path(f"conf/solr/conf/lang/stopwords_{lang}.txt").open() as f:
            return {line.strip() for line in f if line.strip() and not line.startswith("#")}
    except FileNotFoundError:
        logger.warning(f"Stopwords file not found for language: {lang}")
        return set()


@dataclass
class SpellCheckSuggestion:
    """A single token Solr flagged as misspelled, plus the corrections it offered."""

    original_token: str
    """The misspelled token as it appeared in the user's query."""
    suggestions: list[str]
    """Correction words, best (most frequent) first, as ranked by Solr."""
    start_offset: int | None = None
    """Character offset of the token within the query, if Solr reported one."""
    end_offset: int | None = None
    original_freq: int | None = None
    """How often the misspelling occurs in the index, if Solr reported it."""

    @classmethod
    def from_dict(cls, token: str | None, details: dict[str, Any]) -> SpellCheckSuggestion:
        """Build a suggestion from one Solr suggestion-details dict.

        `token` is the query token Solr paired with `details` in its flat
        alternating `suggestions` list. `details` is the object Solr sent for that
        token (offsets/frequency/suggestion list). Solr may represent each suggested
        word as either a bare string or a `{"word": ..., "freq": ...}` dict.
        """

        def words(raw_suggestions: Any) -> list[str]:
            found: list[str] = []
            if not isinstance(raw_suggestions, list):
                return found
            for entry in raw_suggestions:
                word = entry.get("word") if isinstance(entry, dict) else entry
                if isinstance(word, str) and word:
                    found.append(word)
            return found

        return cls(
            original_token=details.get("originalToken") or token or "",
            suggestions=words(details.get("suggestion")),
            start_offset=details.get("startOffset"),
            end_offset=details.get("endOffset"),
            original_freq=details.get("origFreq"),
        )


@dataclass
class SpellCheckCollation:
    """Solr's re-run of the whole query with corrections substituted.

    Open Library sets `spellcheck.collate=false` (see `conf/solr/conf/solrconfig.xml`),
    so Solr does not currently produce this. It is parsed anyway so the data survives
    if that setting is ever turned on.
    """

    collation_query: str | None
    hits: int | None
    misspellings_and_corrections: list[str | list[str]]

    @classmethod
    def from_dict(cls, token: str | None, details: dict[str, Any]) -> SpellCheckCollation:
        """Build a collation from one Solr collation-details dict.

        `token` is the alternating-list token paired with `details`; Solr also
        includes the collation query inside `details`.
        """
        misspellings_and_corrections = details.get("misspellingsAndCorrections") or []
        if not isinstance(misspellings_and_corrections, list):
            misspellings_and_corrections = []

        return cls(
            collation_query=details.get("collationQuery") or token,
            hits=details.get("hits"),
            misspellings_and_corrections=[
                value
                for value in misspellings_and_corrections
                if isinstance(value, str) or (isinstance(value, list) and all(isinstance(item, str) for item in value))
            ],
        )


@dataclass
class SpellCheckResult:
    """Parsed form of Solr's top-level `spellcheck` section."""

    suggestions: list[SpellCheckSuggestion]
    collations: list[SpellCheckCollation]
    correctly_spelled: bool | None
    """Solr's verdict, but only sent when `spellcheck.extendedResults` is set."""
    raw: dict
    """The untouched `spellcheck` dict, so parsing never loses information."""

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> SpellCheckResult | None:
        """Parse Solr's top-level `spellcheck` section.

        Returns None when there is nothing actionable, so callers can treat "Solr sent
        no spellcheck data" and "Solr found nothing to suggest" the same way.

        >>> SpellCheckResult.from_dict({'suggestions': [
        ...     'telivision',
        ...     {'startOffset': 0, 'endOffset': 10,
        ...      'suggestion': [{'word': 'television', 'freq': 310}]},
        ... ]}).suggestions[0]
        SpellCheckSuggestion(original_token='telivision', suggestions=['television'], start_offset=0, end_offset=10, original_freq=None)

        >>> SpellCheckResult.from_dict({'suggestions': [
        ...     'telivision', {'startOffset': 0, 'suggestion': ['television', 'televise']}]}).suggestions[0].suggestions
        ['television', 'televise']

        >>> SpellCheckResult.from_dict({'correctlySpelled': True, 'suggestions': []}) is None
        True
        >>> SpellCheckResult.from_dict(None) is None
        True
        """
        spellcheck = raw if isinstance(raw, dict) else {}
        suggestions = [SpellCheckSuggestion.from_dict(token, details) for token, details in iter_spellcheck_alternating_pairs(spellcheck.get("suggestions"))]
        collations = [SpellCheckCollation.from_dict(token, details) for token, details in iter_spellcheck_alternating_pairs(spellcheck.get("collations"))]

        if not suggestions and not collations:
            return None

        return cls(
            suggestions=suggestions,
            collations=collations,
            correctly_spelled=spellcheck.get("correctlySpelled"),
            raw=spellcheck,
        )

    def primary_correction(self) -> tuple[str, str] | None:
        """Return Solr's highest-ranked correction as `(original_token, suggestion)`.

        Solr ranks suggestions by frequency in the index, so the first usable entry
        is its best guess.
        """
        for entry in self.suggestions:
            if entry.original_token and entry.suggestions:
                return entry.original_token, entry.suggestions[0]
        return None

    def build_corrected_query(self, query: str) -> str | None:
        """Apply this result's corrections to `query`, or None if nothing applies.

        Solr reports character offsets for each misspelled token within `spellcheck.q`
        (the raw query Open Library sent), so corrections are spliced at those offsets.
        If offsets are missing, whole-word token replacement is used as a fallback.
        Returns None when there is no usable correction or the query would be unchanged.
        """
        if not query:
            return None

        corrections = [
            (entry.original_token, entry.suggestions[0], entry.start_offset, entry.end_offset)
            for entry in self.suggestions
            if entry.original_token and entry.suggestions
        ]
        if not corrections:
            return None

        if all(start is not None and end is not None for _, _, start, end in corrections):
            # Splice back-to-front so the offsets of the remaining edits stay valid.
            corrected = query
            for _, word, start, end in sorted(corrections, key=lambda c: c[2], reverse=True):
                corrected = corrected[:start] + word + corrected[end:]
        else:
            # No offsets: fall back to replacing the token on word boundaries, which
            # leaves other words containing it as a substring alone.
            corrected = query
            for token, word, _, _ in corrections:
                corrected = re.sub(rf"\b{re.escape(token)}\b", word, corrected, flags=re.IGNORECASE)

        return corrected if corrected != query else None


def iter_spellcheck_alternating_pairs(entries: Any) -> Iterator[tuple[str | None, dict]]:
    """Yield `(token, details)` pairs from Solr's flat alternating spellcheck lists.

    Solr sends `suggestions` and `collations` as `[name, details, name, details, ...]`
    (e.g. `['telivision', {'startOffset': 0, 'suggestion': [...]}]`). This helper
    accepts that raw list (or None/empty) and yields each details dict paired with
    the most recent string token seen before it. Irregular entries are handled
    defensively: non-string/non-dict items are ignored, a details dict with no
    preceding token yields `(None, details)`, and a new token replaces any previous
    unused token.
    """
    if not isinstance(entries, list):
        return

    token: str | None = None
    for entry in entries:
        if isinstance(entry, str):
            token = entry
        elif isinstance(entry, dict):
            yield token, entry
            token = None


@dataclass
class SearchResponse:
    facet_counts: dict[str, list[tuple[str, str, int]]] | None
    sort: str
    docs: list
    num_found: int
    solr_select: str
    num_found_exact: bool = True
    """False when Solr stopped counting early, making `num_found` a lower bound."""
    raw_resp: dict = None
    highlighting: dict[str, dict[str, list[str]]] | None = None
    error: str = None
    time: float = None
    """Seconds to execute the query"""
    spellcheck: SpellCheckResult | None = None
    """Parsed Solr spellcheck output, or None when Solr offered no corrections.

    Read from the top-level `spellcheck` section of the Solr response. This is data
    carried internally only; no API response exposes it yet, and nothing consumes it
    yet. Which of these suggestions is worth showing is deliberately undecided.
    """

    @staticmethod
    def from_solr_result(
        solr_result: dict | None,
        sort: str,
        solr_select: str,
        time: float,
    ) -> SearchResponse:
        if not solr_result or "error" in solr_result:
            return SearchResponse(
                facet_counts=None,
                sort=sort,
                docs=[],
                num_found=None,
                solr_select=solr_select,
                error=(solr_result.get("error") if solr_result else None),
                time=time,
            )
        else:
            if highlighting := solr_result.get("highlighting"):
                highlighting = SearchResponse.clean_highlighting(highlighting)
            return SearchResponse(
                facet_counts=(dict(process_facet_counts(solr_result["facet_counts"]["facet_fields"])) if "facet_counts" in solr_result else None),
                sort=sort,
                raw_resp=solr_result,
                docs=solr_result["response"]["docs"],
                num_found=solr_result["response"]["numFound"],
                num_found_exact=solr_result["response"].get("numFoundExact", True),
                highlighting=highlighting,
                solr_select=solr_select,
                time=time,
                spellcheck=SpellCheckResult.from_dict(solr_result.get("spellcheck")),
            )

    @staticmethod
    def clean_highlighting(
        highlighting: dict[str, dict[str, list[str]]],
    ) -> dict[str, dict[str, list[str]]] | None:
        """
        Remove highlight fragments that only contain stop words, and sort by most matches.

        :param highlighting: solr highlighting response. e.g. {'OL123W': {'title': ['<em>title</em>']}}

        NOTE: This _should_ be handled by solr automatically, but we had to disable stopwords in solr
        due to a bug. See https://github.com/internetarchive/openlibrary/issues/5393

        >>> highlighting = {'OL123W': {'title': ['<em>title</em>']}}
        >>> SearchResponse.clean_highlighting(highlighting)
        {'OL123W': {'title': ['<em>title</em>']}}

        >>> highlighting = {'OL123W': {'title': ['<em>the</em> <em>title</em>']}}
        >>> SearchResponse.clean_highlighting(highlighting)
        {'OL123W': {'title': ['<em>the</em> <em>title</em>']}}

        >>> highlighting = {'OL123W': {'title': ['<em>the</em> title']}}
        >>> SearchResponse.clean_highlighting(highlighting)

        >>> highlighting = {'OL123W': {'title': ['<em>The</em> title', 'a <em>foobar</em>']}}
        >>> SearchResponse.clean_highlighting(highlighting)
        {'OL123W': {'title': ['a <em>foobar</em>']}}
        """

        def get_matches(fragment: str) -> set[str]:
            # Note: Solr has one wrapping `<em>` per word, even if they are adjacent
            # Note: The Solr response is correctly html escaped, so there should be
            # no `<` in between the `<em>` tags since they are escaped to `&lt;`
            return {word.lower() for word in re.findall(r"<em>([^<]+)</em>", fragment)}

        # For now just to English? In future we might support other languages, but it's unclear
        # which language to use; the book's language or the user's language?
        stopwords = load_stopwords("en")
        for key in list(highlighting):
            highlights = highlighting[key]

            for field in list(highlights):
                highlights[field] = [term for term in highlights[field] if get_matches(term) - stopwords]

                # Sort by most matches
                highlights[field].sort(key=lambda term: len(get_matches(term)), reverse=True)

                # Remove empty
                if not highlights[field]:
                    del highlights[field]

            if not highlights:
                del highlighting[key]

        return highlighting or None


@dataclass
class DidYouMean:
    """A correction that has been *proven* to match documents.

    Only ever constructed after the corrected query has been run against Solr and
    matched at least one document under the same filters and structured terms as the
    original search. Holding one of these means the correction is safe to offer.
    """

    original_query: str
    corrected_query: str
    original_token: str
    """The misspelled word, as it appeared in the user's query."""
    suggestion: str
    """The word Solr proposed in its place."""
    num_found: int
    """How many documents the corrected query matches under the same filters."""


async def find_did_you_mean_async(
    param: dict,
    spellcheck: SpellCheckResult,
    num_found: int | None,
    solr_editions: bool = True,
    request_label: SolrRequestLabel = "BOOK_SEARCH_DID_YOU_MEAN",
) -> DidYouMean | None:
    """Decide whether Solr's correction is safe to offer as a did-you-mean.

    Returns a `DidYouMean` only when the corrected query actually matches documents;
    otherwise None. Callers must treat None as "behave exactly as before", because a
    search with no valid candidate has to look untouched.

    `num_found` is the original search's own hit count and is a hard precondition: a
    did-you-mean is only ever offered when that search returned *nothing*. Offering one
    next to a populated result list is noise, and measured over 9,130 real titles it was
    the entire false-positive population (3 of 400 correctly spelled queries, all of them
    suggestions like "Armageddon" -> "armageddon's"). The gate is cheap because a query
    with a correction almost always already returns zero results -- 734 of 739 measured
    corrections did -- so coverage barely moves, and it costs no extra Solr query.

    `correctlySpelled` is deliberately not the gate: Open Library does not request
    `extendedResults`, so Solr does not send it at all, and even when it is present it
    only describes the query, not whether the correction finds anything.

    Validation deliberately reuses the normal search pipeline -- same scheme, same
    `param` with only `q` swapped -- so filters, sorting and structured clauses carry
    over by construction instead of being reimplemented here. `spellcheck_count=0`
    keeps the checker off so validation cannot recurse into another validation.
    """
    if num_found is None or num_found > 0:
        # Not a zero-result search: nothing to second-guess, so do not spend a query.
        return None

    if not param.get("q"):
        # A structured-only search (author/isbn/subject browse) has no free text to
        # correct, and must never become a did-you-mean candidate.
        return None

    primary = spellcheck.primary_correction()
    if not primary:
        return None

    corrected = spellcheck.build_corrected_query(param["q"])
    if not corrected:
        return None

    # Only `q` changes; every filter and structured term the user applied is kept.
    validation_param = copy.deepcopy(param)
    validation_param["q"] = corrected

    response = await run_solr_query_async(
        WorkSearchScheme(solr_editions=solr_editions),
        validation_param,
        rows=0,
        spellcheck_count=0,  # never ask for spellcheck here: no recursion
        facet=False,
        # "editions" opts into the same edition block-join as /search, so the count
        # reflects the parent/child filtering the real results are subject to.
        fields=["key", "editions"],
        request_label=request_label,
    )
    if not response.num_found:
        return None

    original_token, suggestion = primary
    return DidYouMean(
        original_query=param["q"],
        corrected_query=corrected,
        original_token=original_token,
        suggestion=suggestion,
        num_found=response.num_found,
    )


find_did_you_mean = async_bridge.wrap(find_did_you_mean_async, "find_did_you_mean")


@public
def did_you_mean_search_url(dym: DidYouMean, param: dict) -> str:
    """A /search URL that re-runs the search with `dym`'s corrected query.

    Every other parameter the user applied is carried over, so following the
    suggestion keeps their filters, sort and structured terms instead of dropping
    them and silently widening the search. `doseq` because facets arrive as lists.
    """
    query = {key: value for key, value in param.items() if value and key != "q"}
    query["q"] = dym.corrected_query
    return "/search?" + urllib.parse.urlencode(query, doseq=True)


@public
def did_you_mean_link(dym: DidYouMean, param: dict) -> str:
    """The complete `<a>...</a>` for a did-you-mean, ready to drop into a sentence.

    Templetor's `$:_(...)` is raw output, so this must escape both halves itself:
    `corrected_query` is derived from the user's own query and would otherwise be an
    injection hole. The URL is urlencoded and then escaped for attribute context.
    Rendered as one `%(link)s` placeholder rather than link_start/link_end because the
    link text is dynamic -- translators still position the whole link themselves.

    Uses stdlib `html.escape` rather than markupsafe: markupsafe is only a transitive
    dependency here (via Jinja2), and this module is imported by the web.py worker at
    boot, so an undeclared import would take the whole worker down.
    """
    href = html_escape(did_you_mean_search_url(dym, param))
    text = html_escape(dym.corrected_query)
    return f'<a class="search-did-you-mean__link" href="{href}" data-ol-link-track="Search|DidYouMean">{text}</a>'


def get_doc(doc: SolrDocument):
    """
    Coerce a solr document to look more like an Open Library edition/work. Ish.
    """
    result = web.storage(
        key=doc["key"],
        title=doc["title"],
        url=f"{doc['key']}/{urlsafe(doc['title'])}",
        edition_count=doc["edition_count"],
        ia=doc.get("ia", []),
        collections=(doc.get("ia_collection") or []),
        has_fulltext=doc.get("has_fulltext", False),
        public_scan=doc.get("public_scan_b", bool(doc.get("ia"))),
        lending_edition=doc.get("lending_edition_s", None),
        lending_identifier=doc.get("lending_identifier_s", None),
        authors=[
            web.storage(
                key=key,
                name=name,
                url=f"/authors/{key}/{urlsafe(name or 'noname')}",
                birth_date=doc.get("birth_date", None),
                death_date=doc.get("death_date", None),
            )
            for key, name in zip(doc.get("author_key", []), doc.get("author_name", []))
        ],
        series=[
            web.storage(
                series=web.storage(
                    key=key,
                    name=name,
                ),
                position=position,
            )
            for key, name, position in zip(
                doc.get("series_key", []),
                doc.get("series_name", []),
                doc.get("series_position", []),
            )
        ],
        first_publish_year=doc.get("first_publish_year", None),
        first_edition=doc.get("first_edition", None),
        subtitle=doc.get("subtitle", None),
        cover_edition_key=doc.get("cover_edition_key", None),
        cover_i=doc.get("cover_i", None),
        cover_width=doc.get("cover_width", None),
        cover_height=doc.get("cover_height", None),
        languages=doc.get("language", []),
        id_project_gutenberg=doc.get("id_project_gutenberg", []),
        id_project_runeberg=doc.get("id_project_runeberg", []),
        id_librivox=doc.get("id_librivox", []),
        id_standard_ebooks=doc.get("id_standard_ebooks", []),
        id_openstax=doc.get("id_openstax", []),
        id_cita_press=doc.get("id_cita_press", []),
        id_wikisource=doc.get("id_wikisource", []),
        editions=[
            web.storage(
                {
                    **ed,
                    "title": ed.get("title", "Untitled"),
                    "url": f"{ed['key']}/{urlsafe(ed.get('title', 'Untitled'))}",
                }
            )
            for ed in doc.get("editions", {}).get("docs", [])
        ],
        ratings_average=doc.get("ratings_average", None),
        ratings_count=doc.get("ratings_count", None),
        want_to_read_count=doc.get("want_to_read_count", None),
    )
    for field in doc:
        if field.startswith("trending_"):
            result[field] = doc[field]

    return result


# Params whose repeated values the page reads as a list, as web.input()'s list defaults do.
SEARCH_LIST_PARAMS = (
    "author_key",
    "language",
    "first_publish_year",
    "publisher_facet",
    "subject_facet",
    "person_facet",
    "place_facet",
    "time_facet",
    "public_scan_b",
)

# Results per page, for the page and the Solr query behind it.
SEARCH_ROWS = 20

# The request params that reach Solr; every other param is preserved in links only.
SEARCH_QUERY_PARAMS = (
    "q",
    "title",
    "author",
    "page",
    "sort",
    "isbn",
    "oclc",
    "contributor",
    "publish_place",
    "lccn",
    "ia",
    "first_sentence",
    "publisher",
    "author_key",
    "debug",
    "subject",
    "place",
    "person",
    "time",
    "editions.sort",
    # Availability filters. These are defined in WorkSearchScheme.facet_rewrites
    # (mapping to ebook_access:* Solr clauses) but are not facet_fields, so they
    # must be whitelisted here for the availability filter to take effect.
    "public_scan",
    "print_disabled",
    *sorted(WorkSearchScheme.facet_fields),
)


def clean_search_input(i: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """NFC-normalise and strip each param, renaming the plural aliases; empty values become None.

    Returns the cleaned params, in the input's order, and whether anything changed, so the
    caller can redirect to the cleaned URL instead of rendering it.
    """
    params: dict[str, Any] = {}
    changed = False
    for k, v in i.items():
        if k in plurals:
            params[k] = None
            k = plurals[k]
            changed = True
        clean: Any
        if isinstance(v, list):
            if not v:
                # An absent repeated param stays an empty list, as web.input() leaves it.
                params[k] = []
                continue
            clean = [normalize("NFC", b.strip()) for b in v]
            if clean != v:
                changed = True
            if len(clean) == 1 and clean[0] == "":
                clean = None
        else:
            clean = normalize("NFC", v.strip())
            if clean == "":
                changed = True
                clean = None
            if clean != v:
                changed = True
        params[k] = clean
    return params, changed


def edition_path(isbn_param: str | None) -> str | None:
    """The edition's path for an ISBN, or None when no edition has that ISBN."""
    if not isbn_param:
        return None
    if (isbn := normalize_isbn(isbn_param)) and (ed := Edition.from_isbn(isbn)):
        return ed.key
    return None


def prepare_search_input(i: Mapping[str, Any], path: str = "/search") -> tuple[dict[str, Any], str | None]:
    """Normalise /search's input for the page.

    Returns the cleaned params and, when the request should be redirected before rendering,
    the URL to send instead: in order, the q/q2 merge, the full-text checkbox, the wisbn
    alias, the cleanup redirect, and the ISBN/OLID targets. `i` maps a param to its string,
    or to the list of its values for SEARCH_LIST_PARAMS.

    Edition lookups hit infobase, so a caller on an event loop runs this in a worker thread.
    """
    # Local import: openlibrary.plugins.openlibrary.code imports this module's callers.
    from openlibrary.plugins.openlibrary.code import changequery

    # Enable patrons to search for query q2 within collection q
    # q2 param gets removed and prepended to q via a redirect
    q = str(i.get("q") or "").strip()
    if q and (q2 := str(i.get("q2") or "").strip()):
        query = {k: v for k, v in i.items() if v != []}
        return {}, changequery(query=query, _path=path, q=f"{q2} {q}", q2=None)

    # Send to full-text Search Inside if checkbox checked
    if i.get("search-fulltext"):
        return {}, "/search/inside?" + urlencode({"q": i.get("q", "")})

    params = dict(i)
    if params.get("wisbn"):
        params["isbn"] = params["wisbn"]

    cleaned, changed = clean_search_input(params)
    if changed:
        # The redirect keeps the params it found values for, so an absent repeated param
        # doesn't leave a trailing "?". The params are passed rather than read from web.input().
        query = {k: v for k, v in cleaned.items() if v != []}
        return {}, changequery(query={}, _path=path, **query)

    if redirect := edition_path(cleaned.get("isbn")):
        return {}, redirect

    if q := str(cleaned.get("q") or "").strip():
        if m := re_olid.match(q):
            return {}, f"/{OLID_URLS[m.group(1)]}/{q}"
        if (m := re_isbn_field.match(q)) and (redirect := edition_path(m.group(1))):
            return {}, redirect

    return cleaned, None


def search_param(i: Mapping[str, Any]) -> dict[str, Any]:
    """The params the page and Solr use, in SEARCH_QUERY_PARAMS order."""
    param = {p: i[p] for p in SEARCH_QUERY_PARAMS if i.get(p)}
    # A lone has_fulltext only narrows to ebooks; the page shows its empty state instead.
    return {} if set(param) == {"has_fulltext"} else param


def search_q_list(i: Mapping[str, Any]) -> list[str]:
    """What the search box shows: the query, then its fielded terms (title:, author:, ...)."""
    q_list = []
    if q := str(i.get("q") or "").strip():
        q_list.append(q)
    for k in ("title", "author", "isbn", "subject", "place", "person", "publisher"):
        if i.get(k):
            q_list.append(f"{k}:{fully_escape_query(str(i[k]).strip())}")
    return q_list


def build_search_rows(
    *,
    works: list[Any],
    search_response: SearchResponse,
    layout: str,
    show_librarian_extras: bool,
    reading_states: dict[str, ReadingState],
    user: User | None,
    debug: bool,
) -> list[SearchResultRow]:
    """One result row per work, in the order the page lists them.

    The reader, their reading states and the `?debug` flag are passed in, so building
    and rendering the rows look nothing up.
    """
    # The subject keys are only in a doc when the patron has a sfw cookie.
    subject_keys = [doc.get("subject", []) for doc in search_response.docs]
    return [
        build_search_result_row(
            work,
            user=user,
            show_librarian_extras=show_librarian_extras,
            include_dropper=True,
            reading_states=reading_states,
            layout=layout,
            blur=any(s.startswith("content_warning:") for s in subjects),
            highlighting=(search_response.highlighting or {}).get(work.key),
            seq_index=seq_index,
            debug=debug,
        )
        for seq_index, (work, subjects) in enumerate(zip(works, subject_keys))
    ]


@dataclass(frozen=True)
class WorkSearchPageData:
    """Everything /search's page body renders, built by the /search route."""

    q: str
    q_param: str
    search_response: SearchResponse
    works: list[Any]
    param: dict[str, Any]
    page: int
    rows: int
    readable_count: int | None
    author_suggestions: list[dict[str, str]]
    reading_states: dict[str, ReadingState]
    user: User | None
    layout: str
    nav: SearchNav
    sort_menu: SortMenu
    quality_criteria: list[dict[str, str]]
    is_librarian: bool
    is_admin: bool
    has_solr_editions_enabled: bool
    debug: bool
    debug_fulltext: bool
    # Only FastAPI fills it; the notice above the results needs it.
    search_status: SearchStatus | None = None
    did_you_mean: DidYouMean | None = None


def render_work_search_body(data: WorkSearchPageData) -> str:
    """Render /search's page body from its results.

    Every request-derived value is in `data`: the template reads none itself, and the
    facet partials get the path and query they build their links from.
    """
    # Local import: openlibrary.plugins.worksearch.facets imports this module.
    from openlibrary.plugins.worksearch.facets import (
        render_search_facets,
        render_selected_search_facets,
    )

    has_results = bool(data.param and not data.search_response.error and data.search_response.docs)
    selected_facets = render_selected_search_facets(data.param, data.search_response, data.q_param, path="/search", query=data.param)
    facets = render_search_facets(data.param, facet_counts=data.search_response.facet_counts, path="/search", query=data.param) if has_results else ""
    did_you_mean_link_html = Markup(did_you_mean_link(data.did_you_mean, data.param)) if data.did_you_mean else None
    return render_jinja_template(
        "work_search.html.jinja",
        q=data.q,
        q_param=data.q_param,
        search_response=data.search_response,
        param=data.param,
        page=data.page,
        rows=data.rows,
        readable_count=data.readable_count,
        author_suggestions=data.author_suggestions,
        layout=data.layout,
        nav=data.nav,
        sort_menu=data.sort_menu,
        quality_criteria=data.quality_criteria,
        is_librarian=data.is_librarian,
        is_admin=data.is_admin,
        has_solr_editions_enabled=data.has_solr_editions_enabled,
        debug=data.debug,
        debug_fulltext=data.debug_fulltext,
        search_status=data.search_status,
        passage_query=is_passage_query(data.q),
        fulltext_exclude=[ia for d in data.search_response.docs for ia in d.get("ia", [])],
        total_pages=ceil((data.search_response.num_found or 0) / data.rows),
        result_rows=build_search_rows(
            works=data.works,
            search_response=data.search_response,
            layout=data.layout,
            show_librarian_extras=data.is_librarian,
            reading_states=data.reading_states,
            user=data.user,
            debug=data.debug,
        ),
        selected_facets_html=Markup(selected_facets.html),
        facets_html=Markup(facets),
        did_you_mean_link_html=did_you_mean_link_html,
        urlsafe=urlsafe,
        coverstore_url=get_coverstore_public_url(),
    )


async def works_by_author_async(
    akey: str,
    sort="editions",
    page=1,
    rows=100,
    facet=False,
    has_fulltext=False,
    query: str | None = None,
    request_label: SolrRequestLabel = "UNLABELLED",
):
    """Search Solr for an author's works, enriched with availability."""
    param = {"q": query or "*:*"}
    if has_fulltext:
        param["has_fulltext"] = "true"

    result = await run_solr_query_async(
        WorkSearchScheme(),
        param=param,
        page=page,
        rows=rows,
        sort=sort,
        facet=(
            facet
            and [
                "subject_facet",
                "person_facet",
                "place_facet",
                "time_facet",
            ]
        ),
        request_label=request_label,
        fields=list(WorkSearchScheme.default_fetched_fields | {"editions", "providers"}),
        extra_params=[
            ("fq", f"author_key:{akey}"),
            ("facet.limit", 25),
        ],
    )

    result.docs = [get_doc(doc) for doc in result.docs]
    await add_availability_async([(work.get("editions") or [None])[0] or work for work in result.docs])
    return result


works_by_author = async_bridge.wrap(works_by_author_async)


def top_books_from_author(akey: str, rows=5) -> SearchResponse:
    return run_solr_query(
        WorkSearchScheme(),
        {"q": f"author_key:{akey}"},
        fields=["key", "title", "edition_count", "first_publish_year"],
        sort="editions",
        rows=rows,
        facet=False,
        request_label="MERGE_AUTHORS_TOP_BOOKS",
    )


@public
def sort_menu(selected_sort: str | None, **kwargs) -> SortMenu:
    """The sort menu for the web.py page being served; Templetor renders it with search/sort_options.html.jinja.

    ``kwargs`` go to ``SortMenu.build`` (``scheme``, ``param``, ``default_sort``, ``exclude``).
    """
    user = site.get().get_user()
    return SortMenu.build(
        selected_sort,
        path=web.ctx.get("readable_path", web.ctx.path),
        params=web.input(_method="get"),
        # Same group as the FastAPI pages (ShellUser.is_librarian): librarians, super-librarians and admins.
        can_see_beta_sorts=bool(user and user.is_librarian_or_higher()),
        is_bot=req_context.get().is_bot,
        **kwargs,
    )


async def random_author_search_async(limit=10) -> SearchResponse:
    return await run_solr_query_async(
        AuthorSearchScheme(),
        {"q": "*:*"},
        rows=limit,
        sort="random.hourly",
        request_label="RANDOM_AUTHORS",
    )


async def rewrite_list_query(q: str, page, offset, limit, params: dict):
    """Takes a solr query. If it doesn't contain a /lists/ key, then
    return the query, unchanged, exactly as it entered the
    function. If it does contain a lists key, then use the pagination
    information to fetch the right block of keys from the
    lists_editions and lists_works API and then feed these editions resulting work
    keys into solr as a `{!terms f=key}` filter. This way, we
    can use the solr API to fetch list works and render them in
    carousels in the right format.

    The filter goes into `params["fq"]`, not into the query itself:
    inside the main query the keys would be parsed by edismax as user
    text, which is expensive for long key lists and does not support
    `{!terms}` syntax.
    """
    from openlibrary.core.lists.model import get_work_keys_async

    if list_key_match := re.match(r"^(/people/[^/]+)?/lists/OL\d+L", q):
        # we're making an assumption that q is just a list key
        book_keys = await get_work_keys_async(list_key_match.group(0), offset or 0, limit or 100)

        # {!terms} avoids parsing every key as a BooleanQuery clause; an
        # empty list must match nothing. Append rather than overwrite so any
        # fq filters already present on the query are preserved.
        existing_fq = params.get("fq") or []
        if isinstance(existing_fq, str):
            existing_fq = [existing_fq]
        fq_filter = "{!terms f=key}" + ",".join(book_keys) if book_keys else "-key:*"
        params["fq"] = [*existing_fq, fq_filter]
        q = "*:*"

        # We've applied the offset to fetching get_list_editions to
        # produce the right set of discrete work IDs. We don't want
        # it applied to paginate our resulting solr query.
        offset = 0
        page = 1
    return q, page, offset, limit


@dataclass(frozen=True)
class PreparedQuery:
    """A container for a query that has been prepared for Solr."""

    query: dict
    page: int
    offset: int
    limit: int


async def _process_solr_search_response(response: SearchResponse, fields: str) -> dict:
    """
    Handles the post-processing of the Solr response, which is common
    to both sync and async versions.
    """
    if response.raw_resp is None:
        raise SolrUnavailableError(response.error or "Solr query failed", solr_select=response.solr_select)
    processed_response = response.raw_resp["response"]

    if response.highlighting is not None:
        processed_response["highlighting"] = response.highlighting

    # For backward compatibility
    processed_response["num_found"] = processed_response["numFound"]

    if fields == "*" or "availability" in fields:
        docs_for_availability = [(work["editions"]["docs"][0] if work.get("editions", {}).get("docs") else work) for work in processed_response.get("docs", [])]
        await add_availability_async(docs_for_availability)

    return processed_response


async def _prepare_work_search_query(query: dict, page: int, offset: int, limit: int) -> PreparedQuery:
    """
    Prepares the query by making a deep copy and rewriting list queries,
    returning a structured dataclass.
    """
    # Ensure we don't mutate the `query` passed in by reference
    prepared_query_dict = copy.deepcopy(query)
    prepared_query_dict["wt"] = "json"

    # Deal with special /lists/ key queries
    q_val, new_page, new_offset, new_limit = await rewrite_list_query(prepared_query_dict.get("q", ""), page, offset, limit, params=prepared_query_dict)
    prepared_query_dict["q"] = q_val

    return PreparedQuery(
        query=prepared_query_dict,
        page=new_page,
        offset=new_offset,
        limit=new_limit,
    )


async def work_search_async(
    query: dict,
    sort: str | None = None,
    page: int | None = 1,
    offset: int | None = 0,
    limit: int = 100,
    fields: str | list[str] = "*",
    facet: bool = True,
    spellcheck_count: int | None = None,
    request_label: SolrRequestLabel = "UNLABELLED",
    lang: str | None = None,
    solr_internals_params: SolrInternalsParams | None = None,
) -> dict:
    prepared = await _prepare_work_search_query(query, page, offset, limit)
    scheme = WorkSearchScheme(lang=lang, solr_editions=req_context.get().solr_editions)
    resp = await run_solr_query_async(
        scheme,
        prepared.query,
        rows=prepared.limit,
        page=prepared.page,
        sort=sort,
        offset=prepared.offset,
        fields=fields,
        facet=facet,
        spellcheck_count=spellcheck_count,
        request_label=request_label,
        solr_internals_params=solr_internals_params,
    )

    return await _process_solr_search_response(resp, fields)


def validate_search_json_query(q: str | None) -> str | None:
    if q and len(q) < 3:
        return "Query too short, must be at least 3 characters"

    BLOCKED_QUERIES = {"the"}
    if q and q.lower() in BLOCKED_QUERIES:
        return (f"Invalid query; the following queries are not allowed: {', '.join(sorted(BLOCKED_QUERIES))}",)

    return None


def get_solr_edition_keys_for_work(
    work_key: ThingKey,
    ebooks_only: bool = False,
    limit: int | None = None,
    # Readable copies first, so a limited result is a good pool for picking the main edition
    sort: str = "ebook_access desc,new",
) -> list[ThingKey]:
    """Fetch sorted edition keys from Solr for a normalized `/works/OL123W` work key."""
    if not work_key:
        return []

    work_olid = work_key.removeprefix("/works/")
    extra_params: list[tuple[str, Any]] = [("fq", f"work_key:{work_olid}")]
    if ebooks_only:
        extra_params.append(("fq", "ebook_access:[printdisabled TO *]"))

    rows = limit if limit is not None else 10000

    response = run_solr_query(
        EditionSearchScheme(),
        {"q": "*:*"},
        offset=0,
        rows=rows,
        fields=["key"],
        sort=sort,
        facet=False,
        extra_params=extra_params,
        request_label="WORK_EDITIONS_TABLE",
    )
    if response.error or response.num_found is None:
        raise RuntimeError(response.error or "Solr edition key query failed")
    return [str(doc["key"]) for doc in (response.docs or []) if doc.get("key")]


def setup():
    from openlibrary.plugins.worksearch import (
        autocomplete,
        languages,
        publishers,
        subjects,
    )

    autocomplete.setup()
    subjects.setup()
    publishers.setup()
    languages.setup()


setup()
