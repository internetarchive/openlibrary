from __future__ import annotations

import asyncio
import copy
import functools
import itertools
import logging
import re
import sys
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from math import ceil
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast
from unicodedata import normalize

import web
from markupsafe import Markup, escape

from infogami import config
from infogami.infobase.client import storify
from infogami.utils import delegate
from infogami.utils.context import context
from infogami.utils.view import public, safeint
from openlibrary.accounts import get_current_user
from openlibrary.core import cache
from openlibrary.core.fulltext import is_passage_query
from openlibrary.core.helpers import commify
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.lending import add_availability_async
from openlibrary.core.models import Edition
from openlibrary.fastapi.models import SolrInternalsParams
from openlibrary.i18n import gettext as _
from openlibrary.plugins.openlibrary.processors import urlsafe
from openlibrary.plugins.upstream.utils import (
    get_coverstore_public_url,
    get_language_name,
    safeget,
    urlencode,
    vue_component_html,
)
from openlibrary.plugins.worksearch.author_suggestion import derive_authors
from openlibrary.plugins.worksearch.results import SearchResultRow, build_search_result_row
from openlibrary.plugins.worksearch.schemes.authors import AuthorSearchScheme
from openlibrary.plugins.worksearch.schemes.editions import EditionSearchScheme
from openlibrary.plugins.worksearch.schemes.lists import ListSearchScheme
from openlibrary.plugins.worksearch.schemes.subjects import SubjectSearchScheme
from openlibrary.plugins.worksearch.schemes.works import (
    WorkSearchScheme,
)
from openlibrary.plugins.worksearch.search import execute_solr_query_async
from openlibrary.plugins.worksearch.sort_menu import SortMenu
from openlibrary.settings import get_settings
from openlibrary.solr.query_utils import fully_escape_query
from openlibrary.utils.async_utils import async_bridge
from openlibrary.utils.isbn import normalize_isbn
from openlibrary.utils.request_context import get_request_lang, req_context, set_context_from_legacy_web_py, site
from openlibrary.utils.solr import SolrUnavailableError

if TYPE_CHECKING:
    from requests import Response

    from openlibrary.accounts.model import User
    from openlibrary.core.reading_state import ReadingState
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

    if spellcheck_count:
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


class scan(delegate.page):
    """
    Experimental EAN barcode scanner page to scan and add/view books by their barcodes.
    """

    path = "/barcodescanner"

    def GET(self):
        context.setdefault("show_ol_shell", False)
        body = render_jinja_template("barcodescanner.html.jinja", vue_component_html=vue_component_html)
        # web.py's layout reads the title off the result, already escaped, as from Templetor's $var.
        return web.template.TemplateResult(__body__=body, title=escape(_("Barcode Scanner (Beta)")))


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
    """Normalise /search's input as web.py's handler always has, for either server.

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
        # web.py redirects with the params it found values for, so an absent repeated param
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
    """Everything /search's page body renders, built by either server's handler."""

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


def render_work_search_body(data: WorkSearchPageData) -> str:
    """Render /search's page body from its results, for either server.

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
        urlsafe=urlsafe,
        coverstore_url=get_coverstore_public_url(),
    )


class search(delegate.page):
    """Retire once production routes /search to FastAPI (``openlibrary/fastapi/work_search.py``)."""

    def GET(self):
        params, redirect = prepare_search_input(web.input(**{key: [] for key in SEARCH_LIST_PARAMS}))
        if redirect is not None:
            raise web.seeother(redirect)

        param = search_param(params)
        # web.py 500s on ?page=abc; the page renders its first page instead.
        page = max(safeint(param.get("page", 1), 1), 1)
        sort = param.get("sort")
        rows = SEARCH_ROWS

        if get_settings().expose_solr_internals_params:
            solr_internals_params = SolrInternalsParams.model_validate(dict(params))
        else:
            solr_internals_params = None

        if param:
            search_response, works, readable_count = async_bridge.run(
                _run_work_search_async(param, rows=rows, page=page, sort=sort, solr_internals_params=solr_internals_params)
            )
        else:
            search_response = SearchResponse(facet_counts=None, sort="", docs=[], num_found=0, solr_select="")
            works, readable_count = [], None

        # Surface an author row above the results when the query names the author
        # of one of the top works (see author_suggestion.derive_authors). No extra
        # Solr round-trip: it reuses the docs this same search already returned.
        q_param = " ".join(search_q_list(params))
        author_suggestions = derive_authors(search_response.docs, q_param)
        user = context.get("user")
        is_librarian = bool(user and user.is_librarian_or_higher())
        is_admin = bool(user and user.is_admin())

        # Local imports: openlibrary.fastapi.search imports this module, and the
        # librarian dashboard is only reached from the pages that show it.
        from openlibrary.fastapi.search import SearchNav
        from openlibrary.plugins.openlibrary.librarian_dashboard import get_quality_criteria
        from openlibrary.plugins.upstream.mybooks import get_reading_states

        body = render_work_search_body(
            WorkSearchPageData(
                q=str(params.get("q") or ""),
                q_param=q_param,
                search_response=search_response,
                works=works,
                param=param,
                page=page,
                rows=rows,
                readable_count=readable_count,
                author_suggestions=author_suggestions,
                reading_states=get_reading_states(user, works),
                user=user,
                layout=get_remembered_layout(),
                nav=SearchNav.from_query(web.ctx.path, web.input(_method="get")),
                sort_menu=sort_menu(search_response.sort),
                quality_criteria=get_quality_criteria() if is_librarian else [],
                is_librarian=is_librarian,
                is_admin=is_admin,
                has_solr_editions_enabled=req_context.get().solr_editions,
                debug=bool(params.get("debug")),
                debug_fulltext=bool(params.get("debug_fulltext")),
            )
        )
        context.setdefault("bodyclass", []).append("search-page")
        return web.template.TemplateResult(__body__=body)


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


class advancedsearch(delegate.page):
    """Retire once production routes /advancedsearch to FastAPI (``openlibrary/fastapi/search.py``)."""

    path = "/advancedsearch"

    def GET(self):
        # Local imports: openlibrary.fastapi.search imports this module, and this handler is temporary.
        from markupsafe import escape

        from openlibrary.fastapi.search import AdvancedSearchForm, SearchNav

        params = web.input(_method="get")
        form = AdvancedSearchForm.model_validate(dict(params))
        body = render_jinja_template("search/advancedsearch.html.jinja", form=form, nav=SearchNav.from_query(web.ctx.path, params))
        # web.py's layout reads the title off the result, already escaped, as from Templetor's $var.
        return web.template.TemplateResult(__body__=body, title=escape(_("Advanced Search")))


@dataclass
class ListSearchRequest:
    q: str
    offset: int
    limit: int
    page: int
    fields: str
    sort: str
    api: Literal["", "next"]
    list_type: str = "all"

    @staticmethod
    def from_web_input(i: web.storage) -> ListSearchRequest:
        offset = safeint(i.get("offset", 0), 0)
        limit = safeint(i.get("limit", 20), 20)
        fields = i.get("fields", "")
        if i.get("api") != "next":
            limit = min(1000, limit)
            fields = "key"  # Just need the key since the old API fetches from DB
            if i.get("sort"):
                raise ValueError("sort not supported in the old API")

        if i.get("page"):
            page = safeint(i.page, 1)
            offset = limit * (page - 1)
        else:
            page = offset // limit + 1

        return ListSearchRequest(
            q=i.get("q", ""),
            offset=offset,
            limit=limit,
            page=page,
            fields=fields,
            sort=i.get("sort", ""),
            api=i.get("api", ""),
            list_type=i.get("type", "all"),
        )


# searches for lists and returns results in html format
class list_search(delegate.page):
    path = "/search/lists"

    def GET(self):
        req = ListSearchRequest.from_web_input(web.input(api="next"))
        # Can't set fields when rendering html
        req.fields = "key"
        resp = self.get_results(req, "LIST_SEARCH")
        lists = list(site.get().get_many([doc["key"] for doc in resp.docs]))

        # Local import: openlibrary.fastapi.search imports this module.
        from openlibrary.fastapi.search import SearchNav, lists_search_title

        body = render_jinja_template(
            "search/lists.html.jinja",
            nav=SearchNav.from_query(web.ctx.path, web.input(_method="get")),
            q=req.q,
            sort_menu=sort_menu(req.sort, scheme="lists"),
            type_menu=sort_menu(req.list_type, scheme="list_types", param="type", default_sort="all"),
            search_response=resp,
            previews=[lst.card(user.key if (user := get_current_user()) else None) for lst in lists],
            commified_num_found=commify(resp.num_found),
            page=req.page,
            total_pages=ceil(resp.num_found / req.limit),
        )
        # web.py's layout reads the title off the result, already escaped, as from Templetor's $var.
        return web.template.TemplateResult(__body__=body, title=escape(lists_search_title(req.q)))

    def get_results(
        self,
        req: ListSearchRequest,
        request_label: Literal["LIST_SEARCH", "LIST_SEARCH_API"],
    ):
        return run_solr_query(
            ListSearchScheme(),
            # A type picked without a query browses every list of that type
            {"q": req.q or ("*:*" if req.list_type != "all" else ""), "type": req.list_type},
            offset=req.offset,
            rows=req.limit,
            fields=req.fields,
            sort=req.sort,
            request_label=request_label,
        )


class subject_search(delegate.page):
    path = "/search/subjects"

    def GET(self):
        i = web.input(q="", page=None)
        q = i.q.strip()
        results_per_page = 100
        page = safeint(i.page, 1) if i.page else 1
        offset = (page - 1) * results_per_page
        response = self.get_results(q, offset=offset, limit=results_per_page, request_label="SUBJECT_SEARCH") if q else None

        # Local import: openlibrary.fastapi.search imports this module.
        from openlibrary.fastapi.search import SearchNav, subjects_search_title

        body = render_jinja_template(
            "search/subjects.html.jinja",
            nav=SearchNav.from_query(web.ctx.path, web.input(_method="get")),
            q=q,
            search_response=response,
            commified_num_found=commify(response.num_found) if response and response.num_found is not None else "",
            page=page,
            total_pages=ceil((response.num_found or 0) / results_per_page) if response else 0,
        )
        # web.py's layout reads the title off the result, already escaped, as from Templetor's $var.
        return web.template.TemplateResult(__body__=body, title=escape(subjects_search_title(q)))

    def get_results(
        self,
        q,
        request_label: Literal["SUBJECT_SEARCH", "SUBJECT_SEARCH_API"],
        offset=0,
        limit=100,
    ):
        response = run_solr_query(
            SubjectSearchScheme(),
            {"q": q},
            offset=offset,
            rows=limit,
            sort="work_count desc",
            request_label=request_label,
        )

        return response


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


class author_search(delegate.page):
    path = "/search/authors"

    def GET(self):
        i = web.input(q="", page=None, sort=None)
        q = i.q.strip()
        results_per_page = 100
        page = safeint(i.page, 1) if i.page else 1
        offset = (page - 1) * results_per_page
        sort = i.sort or ""
        resp = (
            self.get_results(
                q,
                offset=offset,
                limit=results_per_page,
                sort=sort,
                request_label="AUTHOR_SEARCH",
            )
            if q
            else None
        )
        # An empty query renders the bare search form, so there is no response to read;
        # num_found is None when Solr errors.
        num_found = (resp.num_found or 0) if resp else 0
        user = site.get().get_user()

        # Local import: openlibrary.fastapi.search imports this module.
        from openlibrary.fastapi.search import SearchNav, authors_search_title

        body = render_jinja_template(
            "search/authors.html.jinja",
            nav=SearchNav.from_query(web.ctx.path, web.input(_method="get")),
            q=q,
            sort_menu=sort_menu(sort, scheme="authors"),
            search_response=resp,
            can_merge=bool(user and user.is_librarian_or_higher()),
            urlsafe=urlsafe,
            coverstore_url=get_coverstore_public_url(),
            commified_num_found=commify(num_found),
            page=page,
            total_pages=ceil(num_found / results_per_page),
        )
        # web.py's layout reads the title off the result, already escaped, as from Templetor's $var.
        return web.template.TemplateResult(__body__=body, title=escape(authors_search_title(q)))

    def get_results(
        self,
        q,
        request_label: Literal["AUTHOR_SEARCH", "AUTHOR_SEARCH_API"],
        offset=0,
        limit=100,
        fields="*",
        sort="",
    ):
        resp = run_solr_query(
            AuthorSearchScheme(),
            {"q": q},
            offset=offset,
            rows=limit,
            fields=fields,
            sort=sort,
            request_label=request_label,
        )

        return resp


async def random_author_search_async(limit=10) -> SearchResponse:
    return await run_solr_query_async(
        AuthorSearchScheme(),
        {"q": "*:*"},
        rows=limit,
        sort="random.hourly",
        request_label="RANDOM_AUTHORS",
    )


random_author_search = async_bridge.wrap(random_author_search_async)


def rewrite_list_query(q: str, page, offset, limit, params: dict):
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
    from openlibrary.core.lists.model import List

    def cached_get_list_book_keys(key: str, offset: int | None, limit: int | None):
        offset = offset or 0
        limit = limit or 100

        # make cacheable
        if "env" not in web.ctx:
            delegate.fakeload()
            set_context_from_legacy_web_py()
        list_doc = site.get().get(key)
        if list_doc is None:
            return []

        lst = cast(List, list_doc)
        return list(itertools.islice(lst.get_work_keys(), offset, offset + limit))

    if list_key_match := re.match(r"^(/people/[^/]+)?/lists/OL\d+L", q):
        # we're making an assumption that q is just a list key
        book_keys = cache.background_memoize(cached_get_list_book_keys, "search.list_books_query", timeout=5 * 60)(list_key_match.group(0), offset, limit)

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


def _prepare_work_search_query(query: dict, page: int, offset: int, limit: int) -> PreparedQuery:
    """
    Prepares the query by making a deep copy and rewriting list queries,
    returning a structured dataclass.
    """
    # Ensure we don't mutate the `query` passed in by reference
    prepared_query_dict = copy.deepcopy(query)
    prepared_query_dict["wt"] = "json"

    # Deal with special /lists/ key queries
    q_val, new_page, new_offset, new_limit = rewrite_list_query(prepared_query_dict.get("q", ""), page, offset, limit, params=prepared_query_dict)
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
    prepared = _prepare_work_search_query(query, page, offset, limit)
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


def _first_or_str(val: Any) -> str:
    if isinstance(val, list) and val:
        return str(val[0])
    return str(val) if val else ""


def _to_str_list(val: Any) -> list[str]:
    if isinstance(val, list):
        return [str(item) for item in val if item]
    return [str(val)] if val else []


class SolrEditionWrapper(web.Storage):
    """Lightweight dict/Storage wrapper around a Solr edition document

    mimicking an Infogami Edition model for book page and editions table views.
    """

    @classmethod
    def from_solr_doc(cls, doc: dict[str, Any]) -> SolrEditionWrapper:
        key = doc.get("key", "")
        title = doc.get("title", "")
        subtitle = doc.get("subtitle", "")
        edition_name = _first_or_str(doc.get("edition_name"))
        publishers = _to_str_list(doc.get("publisher"))
        publish_date = _first_or_str(doc.get("publish_date"))
        publish_year = doc.get("publish_year")
        physical_format = _first_or_str(doc.get("format") or doc.get("physical_format"))

        cover_i = doc.get("cover_i")
        covers = [cover_i] if cover_i else []
        isbn = _to_str_list(doc.get("isbn"))
        isbn_10 = [clean for raw in isbn if len(clean := str(raw).replace("-", "").strip()) == 10]
        isbn_13 = [clean for raw in isbn if len(clean := str(raw).replace("-", "").strip()) == 13]
        lccn = _to_str_list(doc.get("lccn"))
        oclc = _to_str_list(doc.get("oclc"))
        ia = _to_str_list(doc.get("ia"))
        ocaid = ia[0] if ia else (doc.get("ocaid") or "")

        raw_lang = doc.get("language") or []
        if not isinstance(raw_lang, list):
            raw_lang = [raw_lang]
        languages = [
            web.Storage(
                key=lang if str(lang).startswith("/languages/") else f"/languages/{lang}",
                name=str(lang).replace("/languages/", ""),
                type=web.Storage(key="/type/language"),
            )
            for lang in raw_lang
            if lang
        ]

        if availability := doc.get("availability"):
            avail = dict(availability)
        else:
            ebook_access = doc.get("ebook_access")
            if ebook_access == "public":
                status = "open"
            elif ebook_access in ("borrowable", "printdisabled"):
                status = "borrow_available"
            elif ocaid:
                status = "borrow_unavailable"
            else:
                status = "none"
            avail = {"status": status}
            if ocaid:
                avail["identifier"] = ocaid

        raw_work = doc.get("work_key") or []
        if not isinstance(raw_work, list):
            raw_work = [raw_work]
        works = [web.Storage(key=wk if str(wk).startswith("/works/") else f"/works/{wk}") for wk in raw_work if wk]

        return cls(
            key=key,
            type=web.Storage(key="/type/edition"),
            title=title,
            subtitle=subtitle,
            edition_name=edition_name,
            publishers=publishers,
            publisher=publishers,
            publish_date=publish_date,
            publish_year=publish_year,
            physical_format=physical_format,
            format=physical_format,
            cover_i=cover_i,
            cover_id=cover_i,
            covers=covers,
            isbn=isbn,
            isbn_10=isbn_10,
            isbn_13=isbn_13,
            lccn=lccn,
            oclc=oclc,
            oclc_numbers=oclc,
            ia=ia,
            ocaid=ocaid,
            contributors=[],
            languages=languages,
            language=raw_lang,
            has_fulltext=bool(doc.get("has_fulltext", False)),
            ebook_access=doc.get("ebook_access", "no_ebook"),
            availability=avail,
            works=works,
            volumes=[],
        )

    def __missing__(self, key: str) -> Any:
        return None

    def __getattr__(self, key: str) -> Any:
        return self.get(key)

    def get_authors(self) -> list[Any]:
        return []

    def is_fake_record(self) -> bool:
        return False

    def get_cover_aspect_ratio(self) -> float | None:
        return None

    def get_table_of_contents(self) -> None:
        return None

    def get_classifications(self):
        from openlibrary.plugins.upstream.utils import MultiDict

        return MultiDict()

    def get_identifiers(self):
        from openlibrary.plugins.upstream.utils import MultiDict

        return MultiDict()

    def url(self, suffix: str = "", **params: Any) -> str:
        if title := self.get("title"):
            u = f"{self.key}/{urlsafe(title)}{suffix}"
        else:
            u = f"{self.key}{suffix}"
        if params:
            u += f"?{urlencode(params)}"
        return u

    def get_publish_year(self) -> int | None:
        py = self.get("publish_year")
        if isinstance(py, list) and py:
            return py[0]
        if isinstance(py, int):
            return py
        if (pd := self.get("publish_date")) and (m := re.search(r"(\d{4})", str(pd))):
            return int(m.group(1))
        return None

    def _first_isbn_of_length(self, length: int) -> str | None:
        for raw in self.get("isbn") or []:
            clean = str(raw).replace("-", "").strip()
            if len(clean) == length:
                return clean
        return None

    def get_isbn10(self) -> str | None:
        return self._first_isbn_of_length(10)

    def get_isbn13(self) -> str | None:
        return self._first_isbn_of_length(13)

    def get_cover_url(self, size: str = "M") -> str:
        if cover_i := self.get("cover_i"):
            return f"{get_coverstore_public_url()}/b/id/{cover_i}-{size.upper()}.jpg"
        if ocaid := self.get("ocaid"):
            image_sizes = {"S": (116, 58), "M": (180, 360), "L": (500, 500)}
            w, h = image_sizes.get(size.upper(), (180, 360))
            return f"https://archive.org/download/{ocaid}/page/cover_w{w}_h{h}.jpg"
        return "/static/images/icons/avatar_book-sm.png"

    def get_cover(self):
        if self.get("cover_i") and (current_site := site.get(None)):
            from openlibrary.core.models import Image

            return Image(current_site, "b", self["cover_i"])
        return None

    def is_access_restricted(self) -> bool:
        return self.get("ebook_access") == "printdisabled"

    def get_ia_download_link(self, suffix: str = "") -> str:
        if not (ocaid := self.get("ocaid")):
            return ""
        if suffix:
            return f"https://archive.org/download/{ocaid}/{ocaid}{suffix}"
        return f"https://archive.org/download/{ocaid}"


EDITION_TABLE_FIELDS = [
    "key",
    "work_key",
    "title",
    "subtitle",
    "cover_i",
    "ebook_access",
    "publish_date",
    "publish_year",
    "language",
    "publisher",
    "isbn",
    "lccn",
    "format",
    "edition_name",
    "oclc",
    "ia",
    "has_fulltext",
]


def _fetch_work_editions_solr_raw(
    work_olid: str,
    ebooks_only: bool = False,
    limit: int | None = 10,
    sort: str = "new",
) -> list[dict[str, Any]]:
    """Fetch raw edition documents from Solr for a work.

    Arguments and return values are strictly JSON-serializable primitives/dicts
    for compatibility with cache.memcache_memoize.
    """
    clean_work_key = work_olid.strip().rstrip("/").split("/")[-1]
    safe_key = clean_work_key.replace("\\", "\\\\").replace('"', '\\"')

    extra_params: list[tuple[str, Any]] = [("fq", f'work_key:"{safe_key}"')]
    if ebooks_only:
        extra_params.append(("fq", "(has_fulltext:true OR ebook_access:(public OR borrowable OR printdisabled))"))

    rows = limit if limit is not None else 10000

    response = run_solr_query(
        EditionSearchScheme(),
        {"q": "*:*"},
        offset=0,
        rows=rows,
        fields=EDITION_TABLE_FIELDS,
        sort=sort,
        facet=False,
        extra_params=extra_params,
        request_label="WORK_EDITIONS_TABLE",
    )
    return [dict(doc) for doc in (response.docs or [])]


get_cached_work_editions_raw = cache.memcache_memoize(
    _fetch_work_editions_solr_raw,
    key_prefix="work_editions.solr",
    timeout=5 * cache.MINUTE_SECS,
    hash_args=True,
)


def get_solr_editions_for_work(
    work_key: str,
    ebooks_only: bool = False,
    limit: int | None = None,
    sort: str = "new",
    keys: list[str] | None = None,
) -> list[SolrEditionWrapper]:
    """Fetch and return Solr-backed editions for a work.

    Uses the 5-minute memcached layer for default/bounded page queries,
    and ensures any explicitly requested keys are present in the result.
    """
    clean_work_key = work_key.strip().rstrip("/").split("/")[-1]

    # Use memcached layer for default bounded queries (e.g. limit=10)
    if limit is not None and limit <= 100:
        raw_docs = get_cached_work_editions_raw(clean_work_key, ebooks_only, limit, sort)
    else:
        raw_docs = _fetch_work_editions_solr_raw(clean_work_key, ebooks_only, limit, sort)

    editions = [SolrEditionWrapper.from_solr_doc(doc) for doc in raw_docs]

    # Ensure explicitly requested keys are present
    if keys:
        present_keys = {ed.key for ed in editions}
        missing_keys = [k for k in keys if k not in present_keys]
        if missing_keys:
            for missing_key in missing_keys:
                clean_ed_key = missing_key.strip().rstrip("/").split("/")[-1]
                safe_ed_key = clean_ed_key.replace("\\", "\\\\").replace('"', '\\"')
                missing_ed: Any = None
                try:
                    solr_res = run_solr_query(
                        EditionSearchScheme(),
                        {"q": "*:*"},
                        offset=0,
                        rows=1,
                        fields=EDITION_TABLE_FIELDS,
                        facet=False,
                        extra_params=[("fq", f'key:"/books/{safe_ed_key}"')],
                        request_label="WORK_EDITIONS_TABLE",
                    )
                    if solr_res.docs:
                        missing_ed = SolrEditionWrapper.from_solr_doc(dict(solr_res.docs[0]))
                except Exception:  # noqa: BLE001
                    logger.debug("Failed to fetch requested edition key %s from Solr", missing_key)
                if missing_ed is None and (current_site := site.get(None)):
                    missing_ed = current_site.get(missing_key)
                if missing_ed is not None:
                    editions.append(missing_ed)

            editions.sort(
                key=lambda ed: ed.get_publish_year() if hasattr(ed, "get_publish_year") and ed.get_publish_year() is not None else -sys.maxsize,
                reverse=True,
            )

    ocaids = [ed.ocaid for ed in editions if getattr(ed, "ocaid", None)]
    if ocaids:
        try:
            from openlibrary.core import lending

            availabilities = lending.get_availability("identifier", ocaids)
            for ed in editions:
                if getattr(ed, "ocaid", None):
                    ed.availability = availabilities.get(ed.ocaid) or {"status": "error"}
        except Exception:
            logger.debug("Failed to fetch lending availability for editions", exc_info=True)

    return editions


def setup():
    from openlibrary.plugins.worksearch import (
        autocomplete,
        bulk_search,
        languages,
        publishers,
        subjects,
    )

    bulk_search.setup()
    autocomplete.setup()
    subjects.setup()
    publishers.setup()
    languages.setup()


setup()
