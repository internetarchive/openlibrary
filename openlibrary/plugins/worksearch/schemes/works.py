import logging
import re
from collections.abc import Callable
from copy import deepcopy
from datetime import datetime
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, cast

import luqum.tree
from luqum.parser import parser

import infogami
from openlibrary.fastapi.models import SolrInternalsParams
from openlibrary.plugins.upstream.utils import convert_iso_to_marc
from openlibrary.plugins.worksearch.schemes import SearchScheme
from openlibrary.solr.query_utils import (
    EmptyTreeError,
    fully_escape_query,
    luqum_deepcopy,
    luqum_parser,
    luqum_remove_child,
    luqum_remove_field,
    luqum_remove_unfielded,
    luqum_replace_child,
    luqum_replace_field,
    luqum_traverse,
)

if TYPE_CHECKING:
    from openlibrary.plugins.upstream.models import Edition
from openlibrary.utils.ddc import (
    normalize_ddc,
    normalize_ddc_prefix,
    normalize_ddc_range,
)
from openlibrary.utils.isbn import normalize_isbn
from openlibrary.utils.lcc import (
    normalize_lcc_prefix,
    normalize_lcc_range,
    short_lcc_to_sortable_lcc,
)
from openlibrary.utils.request_context import get_preferred_lang, req_context, site

logger = logging.getLogger("openlibrary.worksearch")
re_author_key = re.compile(r"(OL\d+A)")
re_work_key = re.compile(r"(OL\d+W)")

# Local params for solr's "more like this" query parser, used by the `like:`
# search field. See
# https://solr.apache.org/guide/solr/latest/query-guide/other-parsers.html#more-like-this-query-parser
# Calibrated against the production index (~44M works) via
# /developers/more-like-this; the thresholds are absolute document counts, so
# they do not transfer to a small index. On a local dev index nothing clears
# `mindf`, and `like:` returns nothing until you lower it (the dev page exposes
# every value below as an `mlt_*` url param).
MLT_LOCAL_PARAMS = MappingProxyType(
    {
        # Fields whose terms describe what a work "is about". The parser rebuilds
        # the seed work's terms from the *stored* values of these fields, so each
        # one must have stored="true" in the solr schema (note the `*_facet`
        # variants do not). `title` earns its place: without it a seed's own
        # sequels and series stop matching at all.
        "qf": "subject^4 person^2 place^2 time^2 title author_name",
        # Default is 2, which throws away nearly every term we care about: a
        # subject/person/place is usually listed once per work, so its term
        # frequency is 1.
        "mintf": "1",
        # Terms rarer than this are mostly cataloguing noise, and being rare they
        # score high enough to drag a whole result set off-topic.
        "mindf": "2000",
        # Terms more common than this (~5% of works) say nothing about subject
        # matter. Not lower: genre-level terms like "Science fiction" land in the
        # high hundreds of thousands and are exactly what relates a series.
        "maxdf": "2000000",
        "maxqt": "50",
        # False on purpose. Weighting each term by how distinctive it is sounds
        # right, but it makes one idiosyncratic subject heading outweigh broad
        # agreement and surfaces obscure books over a seed's own sequels.
        # Unweighted, a work matching many of the seed's terms wins, which is
        # the behaviour we want.
        "boost": "false",
    }
)


class WorkSearchScheme(SearchScheme):
    universe = frozenset(["type:work"])
    all_fields = frozenset(
        {
            "key",
            "redirects",
            "title",
            "subtitle",
            "alternative_title",
            "alternative_subtitle",
            "chapter",
            "cover_i",
            "ebook_access",
            "ebook_provider",
            "edition_count",
            "edition_key",
            "format",
            "by_statement",
            "publish_date",
            "lccn",
            "lexile",
            "ia",
            "ia_collection",
            "oclc",
            "isbn",
            "contributor",
            "publish_place",
            "publisher",
            "first_sentence",
            "author_key",
            "author_name",
            "author_alternative_name",
            "genre_key",
            "genre_name",
            "subgenre_key",
            "subgenre_name",
            "audience_key",
            "audience_name",
            "content_warning_key",
            "content_warning_name",
            "content_format_key",
            "content_format_name",
            "literary_form_key",
            "literary_form_name",
            "award_key",
            "award_name",
            "subject",
            "person",
            "place",
            "time",
            "has_fulltext",
            "title_suggest",
            "publish_year",
            "language",
            "number_of_pages_median",
            "publisher_facet",
            "author_facet",
            "first_publish_year",
            "ratings_count",
            "readinglog_count",
            "want_to_read_count",
            "currently_reading_count",
            "already_read_count",
            "stopped_reading_count",
            "series_key",
            "series_name",
            "series_position",
            # Subjects
            "subject_key",
            "person_key",
            "place_key",
            "time_key",
            # Classifications
            "lcc",
            "ddc",
            "lcc_sort",
            "ddc_sort",
            "osp_count",
            # Trending
            "trending_score_hourly_sum",
            "trending_z_score",
        }
    )
    non_solr_fields = frozenset(
        {
            "description",
            "providers",
            "work.description",
            "editions.description",
            "editions.providers",
            # Dotted-only: a bare name is expanded into both `work.X` and
            # `editions.X`, and a price belongs to a printing, not to a work.
            "editions.opds_acquisitions",
        }
    )
    # Fields that aren't solr fields at all, but which the scheme rewrites into
    # solr query syntax in q_to_solr_params.
    query_only_fields = frozenset({"like"})
    facet_fields = frozenset(
        {
            "has_fulltext",
            "author_facet",
            "language",
            "first_publish_year",
            "publisher_facet",
            "subject_facet",
            "person_facet",
            "place_facet",
            "time_facet",
            "public_scan_b",
        }
    )
    field_name_map = MappingProxyType(
        {
            "author": "author_name",
            "authors": "author_name",
            "by": "author_name",
            "number_of_pages": "number_of_pages_median",
            "publishers": "publisher",
            "subtitle": "alternative_subtitle",
            "title": "alternative_title",
            "work_subtitle": "subtitle",
            "work_title": "title",
            "trending": "trending_z_score",
        }
    )
    sorts = MappingProxyType(
        {
            "editions": "edition_count desc",
            "old": "def(first_publish_year, 9999) asc",
            "new": "first_publish_year desc",
            "trending_score_hourly_sum": "def(trending_score_hourly_sum, 0) desc",
            "trending_score_hourly_sum asc": "def(trending_score_hourly_sum, 0) asc",
            "trending_score_hourly_sum desc": "def(trending_score_hourly_sum, 0) desc",
            "trending": "def(trending_z_score, 0) desc",
            "trending asc": "def(trending_z_score, 0) asc",
            "trending desc": "def(trending_z_score, 0) desc",
            "rating": "ratings_sortable desc",
            "rating asc": "ratings_sortable asc",
            "rating desc": "ratings_sortable desc",
            "readinglog": "readinglog_count desc",
            "want_to_read": "want_to_read_count desc",
            "currently_reading": "currently_reading_count desc",
            "already_read": "already_read_count desc",
            "stopped_reading": "stopped_reading_count desc",
            "title": "title_sort asc",
            "scans": "ebook_count_i desc",  # Legacy, used in some collections
            # Classifications
            "lcc_sort": "lcc_sort asc",
            "lcc_sort asc": "lcc_sort asc",
            "lcc_sort desc": "lcc_sort desc",
            "ddc_sort": "ddc_sort asc",
            "ddc_sort asc": "ddc_sort asc",
            "ddc_sort desc": "ddc_sort desc",
            # Ebook access
            "ebook_access": "ebook_access desc",
            "ebook_access asc": "ebook_access asc",
            "ebook_access desc": "ebook_access desc",
            # Open Syllabus Project
            "osp_count": "osp_count desc",
            "osp_count asc": "osp_count asc",
            "osp_count desc": "osp_count desc",
            # Key
            "key": "key asc",
            "key asc": "key asc",
            "key desc": "key desc",
            # Random
            "random": "random_1 asc",
            "random asc": "random_1 asc",
            "random desc": "random_1 desc",
            "random.hourly": lambda: f"random_{datetime.now():%Y%m%dT%H} asc",
            "random.daily": lambda: f"random_{datetime.now():%Y%m%d} asc",
        }
    )
    default_fetched_fields = frozenset(
        {
            "key",
            "author_name",
            "author_key",
            "title",
            "subtitle",
            "series_key",
            "series_name",
            "series_position",
            "edition_count",
            "ebook_access",
            "ia",
            "has_fulltext",
            "first_publish_year",
            "cover_i",
            "cover_width",
            "cover_height",
            "cover_edition_key",
            "public_scan_b",
            "lending_edition_s",
            "lending_identifier_s",
            "language",
            "ia_collection",
            # FIXME: These should be fetched from book_providers, but can't cause circular
            # dep
            "id_project_gutenberg",
            "id_project_runeberg",
            "id_librivox",
            "id_standard_ebooks",
            "id_openstax",
            "id_cita_press",
            "id_wikisource",
        }
    )
    facet_rewrites = MappingProxyType(
        {
            ("public_scan", "true"): "ebook_access:public",
            ("public_scan", "false"): "-ebook_access:public",
            ("print_disabled", "true"): "ebook_access:printdisabled",
            ("print_disabled", "false"): "-ebook_access:printdisabled",
            (
                "has_fulltext",
                "true",
            ): lambda: f"ebook_access:[{get_fulltext_min()} TO *]",
            (
                "has_fulltext",
                "false",
            ): lambda: f"ebook_access:[* TO {get_fulltext_min()}]",
        }
    )
    # These are extra public api params on top of facets, which are also public
    public_api_params = frozenset(
        {
            "title",
            "publisher",
            "oclc",
            "lccn",
            "contributor",
            "subject",
            "place",
            "person",
            "time",
            "author_key",
            "author",
            "isbn",
        }
    )

    solr_editions: bool = True

    def __init__(self, lang: str | None = None, solr_editions: bool = True):
        self.solr_editions = solr_editions
        super().__init__(lang=lang or get_preferred_lang())

    def is_search_field(self, field: str):
        # New variable introduced to prevent rewriting the input.
        if field.startswith(("work.", "edition.")):
            return self.is_search_field(field.partition(".")[2])
        return super().is_search_field(field) or field in self.query_only_fields or field.startswith("id_")

    def transform_user_query(self, user_query: str, q_tree: luqum.tree.Item) -> luqum.tree.Item:
        has_search_fields = False
        for node, parents in luqum_traverse(q_tree):
            if isinstance(node, luqum.tree.SearchField):
                has_search_fields = True
                if node.name == "isbn":
                    isbn_transform(node)
                if node.name in ("lcc", "lcc_sort"):
                    lcc_transform(node)
                if node.name in ("ddc", "ddc_sort"):
                    ddc_transform(node)

        if not has_search_fields:
            # If there are no search fields, maybe we want just an isbn?
            isbn = normalize_isbn(user_query)
            if isbn and len(isbn) in (10, 13):
                q_tree = luqum_parser(f"isbn:({isbn})")

        return q_tree

    def build_q_from_params(self, params: dict[str, Any]) -> str:
        q_list = []
        for k in self.public_api_params & set(params):
            values = params[k] if isinstance(params[k], list) else [params[k]]
            for val in values:
                # A blank value would build `field:()`, which is not valid lucene
                if not val.strip():
                    continue
                if k == "author":
                    v = val.strip()
                    m = re_author_key.search(v)
                    if m:
                        q_list.append(f"author_key:({m.group(1)})")
                    else:
                        v = fully_escape_query(v)
                        q_list.append(f"(author_name:({v}) OR author_alternative_name:({v}))")
                elif k == "isbn":
                    normalized = normalize_isbn(val)
                    q_list.append(f"isbn:({normalized or fully_escape_query(val)})")
                else:
                    q_list.append(f"{k}:({fully_escape_query(val)})")

        return " AND ".join(q_list)

    def q_to_solr_params(  # noqa: PLR0915, C901
        self,
        q: str,
        solr_fields: set[str],
        cur_solr_params: list[tuple[str, str]],
        highlight: bool = False,
        solr_internals_params: SolrInternalsParams | None = None,
    ) -> list[tuple[str, str]]:
        new_params: list[tuple[str, str]] = []

        # We need to parse the tree so that it gets transformed using the
        # special OL query parsing rules (different from default solr!)
        # See luqum_parser for details.
        work_q_tree = luqum_parser(q)

        # `like:` clauses become a more-like-this query, which can't live inside
        # the edismax/parent queries the rest of the tree becomes, so lift them
        # out before anything else looks at the tree.
        work_q_tree, mlt_seed_keys, saw_like = pop_mlt_seed_keys(work_q_tree)
        mlt_query = None
        if mlt_seed_keys:
            seed_params = [f"mltSeed{i}" for i in range(len(mlt_seed_keys))]
            new_params += list(zip(seed_params, mlt_seed_keys))
            mlt_query = build_mlt_query(
                seed_params,
                mlt_seed_keys,
                solr_internals_params.mlt_overrides() if solr_internals_params else None,
            )
        elif saw_like:
            # `like:` named no work, so nothing can be similar to it. Spelled
            # out as a positive/negative pair rather than a bare `-*:*`, which
            # only matches nothing by way of solr's pure-negative rewriting.
            mlt_query = "(*:* -*:*)"

        # Removes the work prefix from fields; used as the callable argument for 'luqum_replace_field'
        def remove_work_prefix(field: str) -> str:
            return field.partition(".")[2] if field.startswith("work.") else field

        # Removes the indicator prefix from queries with the 'work field' before appending them to parameters.
        final_work_query = deepcopy(work_q_tree)
        luqum_replace_field(final_work_query, remove_work_prefix)
        try:
            luqum_remove_field(final_work_query, lambda f: f.startswith("edition."))
        except EmptyTreeError:
            # If the whole tree is removed, we should just search for everything
            final_work_query = luqum_parser("*:*")

        new_params.append(("userWorkQuery", str(final_work_query)))

        # This full work query uses solr-specific syntax to add extra parameters
        # to the way the search is processed. We are using the edismax parser.
        # See https://solr.apache.org/guide/8_11/the-extended-dismax-query-parser.html
        # This is somewhat synonymous to setting defType=edismax in the
        # query, but much more flexible. We wouldn't be able to do our
        # complicated parent/child queries with defType!

        edismax_params = SolrInternalsParams(
            solr_q_op="AND",
            # qf: the fields to query un-prefixed parts of the query.
            # e.g. 'harry potter' becomes
            # 'text:(harry potter) OR alternative_title:(harry potter)^20 OR ...'
            # TODO: Change solr's text field to exclude first_sentence, by_statement, title, subtitle,
            # alternative_subtitle . Then can replace most of qf with just text.
            solr_qf="alternative_title^40 author_name^40 series_name^5 chapter series_position author_alternative_name subject place person time series_key author_key ia oclc lccn isbn key edition_key publisher contributor",  # noqa: E501
            # pf: phrase fields. This increases the score of documents that
            # match the query terms in close proximity to each other.
            solr_pf="alternative_title^50 author_name^50 series_name^5",
            solr_pf2="alternative_title^20 author_name^20 series_name^5 chapter^5",
            # OL's popularity prior. Dropped for more-like-this queries: it is
            # *additive* with the similarity score and of comparable magnitude,
            # so it reorders by fame rather than likeness — measured on
            # production, it made a linear algebra textbook recommend "Eat That
            # Frog" and returned the same few bestsellers for every seed.
            solr_boost=(
                None
                if mlt_query
                else "sum(mul(20,log(sum(3,edition_count))),min(50,def(already_read_count,0)),mul(35,log(div(sum(4,def(readinglog_count,0)), 4))))"
            ),
            # v: the query to process with the edismax query parser. Note
            # we are using a solr variable here; this reads the url parameter
            # arbitrarily called userWorkQuery.
            solr_v="$userWorkQuery",
        )
        if solr_internals_params:
            edismax_params = SolrInternalsParams.override(edismax_params, solr_internals_params)

        full_work_query = edismax_params.to_solr_edismax_subquery()
        ed_q = None
        ed_filter_q = None
        full_ed_query = None
        editions_fq = []
        if self.solr_editions and "editions:[subquery]" in solr_fields:
            WORK_FIELD_TO_ED_FIELD: dict[str, str | Callable[[str], str]] = {
                # Internals
                "edition_key": "key",
                # Display data
                "title": "title",
                "title_suggest": "title_suggest",
                "subtitle": "subtitle",
                "alternative_title": "alternative_title",
                "alternative_subtitle": "subtitle",
                "cover_i": "cover_i",
                # Author fields are duplicated onto editions only so unprefixed queries match via the
                # edition qf; every edition has its work's authors, so forwarding them would be redundant.
                # Misc useful data
                "format": "format",
                "language": "language",
                "chapter": "chapter",
                "publisher": "publisher",
                "publisher_facet": "publisher_facet",
                "publish_date": "publish_date",
                "publish_year": "publish_year",
                # Identifiers
                "isbn": "isbn",
                # 'id_*': 'id_*', # Handled manually for now to match any id field
                "ebook_access": "ebook_access",
                # IA
                "has_fulltext": "has_fulltext",
                "ia": "ia",
                "ia_collection": "ia_collection",
                "ia_box_id": "ia_box_id",
                "public_scan_b": "public_scan_b",
            }

            def convert_work_field_to_edition_field(
                field: str,
            ) -> str | Callable[[str], str] | None:
                """
                Convert a SearchField name (eg 'title') to the correct fieldname
                for use in an edition query.

                If no conversion is possible, return None.
                """
                if field in WORK_FIELD_TO_ED_FIELD:
                    return WORK_FIELD_TO_ED_FIELD[field]
                elif field.startswith("id_"):
                    return field
                elif self.is_search_field(field) or field in self.facet_fields:
                    return None
                else:
                    raise ValueError(f"Unknown field: {field}")

            def convert_work_query_to_edition_query(work_query: str) -> str:
                """
                Convert a work query to an edition query. Mainly involves removing
                invalid fields, or renaming fields as necessary.
                """
                q_tree = luqum_parser(work_query)
                for node, parents in luqum_traverse(q_tree):
                    if isinstance(node, luqum.tree.SearchField) and node.name != "*":
                        if node.name.startswith("edition."):
                            ed_field = node.name.partition(".")[2]
                        else:
                            ed_field = node.name

                        new_name = convert_work_field_to_edition_field(ed_field)
                        if new_name is None:
                            try:
                                luqum_remove_child(node, parents)
                            except EmptyTreeError:
                                # Deleted the whole tree! Nothing left
                                return ""
                        elif isinstance(new_name, str):
                            parent = parents[-1] if parents else None
                            # Prefixing with + makes the field mandatory
                            if isinstance(
                                parent,
                                (
                                    luqum.tree.Not,
                                    luqum.tree.Prohibit,
                                    luqum.tree.OrOperation,
                                ),
                            ):
                                node.name = new_name
                            else:
                                node.name = f"+{new_name}"
                            if new_name == "key":
                                # need to convert eg 'edition_key:OL123M' to
                                # 'key:(/books/OL123M)'. Or
                                # key:(/books/OL123M OR /books/OL456M)
                                for n, n_parents in luqum_traverse(node.expr):
                                    if isinstance(n, (luqum.tree.Word, luqum.tree.Phrase)):
                                        val = n.value if isinstance(n, luqum.tree.Word) else n.value[1:-1]
                                        val = val.removeprefix("/books/")
                                        n.value = f'"/books/{val}"'
                        elif callable(new_name):
                            # Replace this node with a new one
                            # First process the expr
                            new_expr = convert_work_query_to_edition_query(str(node.expr))
                            new_node = luqum.tree.Group(luqum_parser(new_name(new_expr)))
                            if parents:
                                luqum_replace_child(parents[-1], node, new_node)
                            else:
                                return convert_work_query_to_edition_query(str(new_node))
                        else:
                            # Shouldn't happen
                            raise ValueError(f"Invalid new_name: {new_name}")
                return str(q_tree)

            # Move over all fq parameters that can be applied to editions.
            # These are generally used to handle facets.
            editions_fq = ["type:edition"]
            for param_name, param_value in cur_solr_params:
                if param_name != "fq" or param_value.startswith("type:"):
                    continue
                if param_value.startswith("{!"):
                    # Local-params syntax (e.g. {!terms f=key}...) isn't a plain field:value pair.
                    continue
                field_name, field_val = param_value.split(":", 1)
                # facet_rewrites can produce negated fq values like
                # '-ebook_access:public' (from public_scan=false). The leading
                # '-' is Solr negation syntax, not part of the field name —
                # strip it before lookup and re-apply to the rewritten field.
                negate = field_name.startswith("-")
                if negate:
                    field_name = field_name[1:]
                if ed_field := convert_work_field_to_edition_field(field_name):
                    if negate:
                        # A pure-negative query matches nothing inside the
                        # block-join `filters=$editions.fq` local param (it gets
                        # no top-level `*:*` fixup the way a real `fq` does), so
                        # an unguarded `-ebook_access:public` zeroed out the
                        # "Borrow online" filter (public_scan=false). Anchor
                        # with `*:*` so it subtracts instead of matching nothing.
                        editions_fq.append(f"(*:* -{ed_field}:{field_val})")
                    else:
                        editions_fq.append(f"{ed_field}:{field_val}")
            for fq in editions_fq:
                new_params.append(("editions.fq", fq))

            user_lang = convert_iso_to_marc(self.lang) or "eng"

            ed_q = convert_work_query_to_edition_query(str(work_q_tree))
            # Note that if there is no edition query (because no fields in
            # the user's work query apply), we use the special value *:* to
            # match everything, but still get boosting.
            new_params.append(("userEdQuery", ed_q or "*:*"))
            # Needs to also set this on the editions subquery; subqueries appear
            # to have their own scope for template parameters, so in order
            # for `userEdQuery` to be available to `editions.q`, we will
            # need to specify it twice.
            new_params.append(("editions.userEdQuery", ed_q or "*:*"))
            new_params.append(("editions.ol.label", "EDITION_MATCH"))

            # Unfielded terms already had to match the work (possibly via
            # work-only fields like subject), so they only rank editions; the
            # fielded parts of the edition query must hold on a single edition.
            if ed_q and (ed_filter_tree := luqum_remove_unfielded(parser.parse(ed_q))):
                ed_filter_q = str(ed_filter_tree).strip()
                new_params.append(("userEdFilterQuery", ed_filter_q))
                new_params.append(("editions.userEdFilterQuery", ed_filter_q))

            # See qf in work_query. Edition docs only carry a subset of
            # the work-level fields (see EditionSolrBuilder.build()), so
            # this only lists fields that are actually populated on them.
            ed_qf = "title subtitle publisher isbn oclc lccn ia key author_key alternative_title^4 author_name^4 author_alternative_name^4 chapter^4"
            # Reading from the url parameter userEdQuery. This lets us avoid
            # having to try to escape the query in order to fit inside this
            # other query.
            full_ed_query = f'({{!edismax v=$userEdQuery qf="{ed_qf}"}})'
            ed_filter_query = f'({{!edismax v=$userEdFilterQuery qf="{ed_qf}"}})'
            # Boost which edition is promoted to the top
            ed_boosts = " ".join(
                (
                    f"language:{user_lang}^40",
                    "ebook_access:public^10",
                    "ebook_access:borrowable^8",
                    "ebook_access:printdisabled^2",
                    "cover_i:*^2",
                )
            )

        q_clauses = [full_work_query]
        if mlt_query:
            q_clauses.append(mlt_query)
        if ed_filter_q or len(editions_fq) > 1:
            # The elements in _this_ edition query should cause works not to
            # match _at all_ if matching editions are not found
            new_params.append(("fullEdFilterQuery", cast(str, ed_filter_query) if ed_filter_q else "*:*"))
            q_clauses.append(
                # This is using the special parent query syntax to, on top of
                # the user's `full_work_query`, also only find works which have
                # editions matching the edition query.
                # Also include edition-less works (i.e. edition_count:0)
                '(_query_:"{!parent which=type:work v=$fullEdFilterQuery filters=$editions.fq}" OR edition_count:0)'
            )
        if len(q_clauses) == 1:
            new_params.append(("q", full_work_query))
        else:
            # All clauses are mandatory; scores still sum, so relevance from each
            # (edismax boosts, more-like-this similarity) contributes.
            new_params.append(("q", " ".join(f"+{clause}" for clause in q_clauses)))

        if highlight:
            highlight_fields = ("subject", "chapter")
            try:
                # This can throw the EmptyTreeError if nothing remains in the query
                highlight_query = luqum_deepcopy(work_q_tree)
                luqum_remove_field(
                    highlight_query,
                    lambda f: f not in highlight_fields,
                )
                new_params.append(("hl", "true"))
                # NOTE: This only applies to the work, really
                new_params.append(("hl.fl", ",".join(highlight_fields)))
                new_params.append(("hl.q", str(highlight_query)))
                new_params.append(("hl.snippets", "10"))
                # Fragments are rendered as raw HTML; Solr only escapes them with this.
                new_params.append(("hl.encoder", "html"))
                # we can't trim e.g. chapter since it has a specific structure with the pipes
                new_params.append(("hl.fragsize", "0"))
            except EmptyTreeError:
                # nothing to highlight
                pass

        if full_ed_query:
            edition_fields = {f.split(".", 1)[1] for f in solr_fields if f.startswith("editions.")}
            if not edition_fields:
                edition_fields = solr_fields - {
                    # Default to same fields as for the work...
                    "editions:[subquery]",
                    # but exclude the author fields since they're primarily work data;
                    # they only exist on editions to improve search matches.
                    "author_name",
                    "author_key",
                    "author_alternative_name",
                    "author_facet",
                }
            # The elements in _this_ edition query will match but not affect
            # whether the work appears in search results
            new_params.append(
                (
                    "editions.q",
                    " ".join(
                        (
                            # Here we use the special terms parser to only filter the
                            # editions for a given, already matching work '_root_' node.
                            "+({!terms f=_root_ v=$row.key})",
                            f"+{ed_filter_query}" if ed_filter_q else "",
                            # Editions matching the full query (incl. unfielded terms)
                            # always rank above those that don't
                            f"{full_ed_query}^=1000",
                            full_ed_query,
                            ed_boosts,
                        )
                    ),
                )
            )
            new_params.append(("editions.rows", "1"))
            new_params.append(("editions.fl", ",".join(edition_fields)))
        return new_params

    def add_non_solr_fields(
        self,
        non_solr_fields: set[str],
        solr_result: dict,
    ) -> None:
        from openlibrary.plugins.upstream.models import Edition, Work

        prefixed_fields = {
            prefixed_field for field in non_solr_fields for prefixed_field in ((field,) if "." in field else (f"work.{field}", f"editions.{field}"))
        }
        need_works = any(field.startswith("work.") for field in prefixed_fields)
        need_editions = any(field.startswith("editions.") for field in prefixed_fields)

        # Augment with data from db
        keys: list[str] = []
        if need_works:
            keys += [doc["key"] for doc in solr_result["response"]["docs"]]

        if need_editions:
            keys += [ed_doc["key"] for doc in solr_result["response"]["docs"] for ed_doc in doc.get("editions", {}).get("docs", [])]

        things = cast(list[Work | Edition], site.get().get_many(keys))
        key_to_thing = {t.key: t for t in things if t.key in keys}

        from openlibrary.book_providers import get_acquisitions
        from openlibrary.core.acquisitions import MAX_DB_INT, MAX_EDITIONS_PER_QUERY
        from openlibrary.core.acquisitions import Acquisition as StoredAcquisition
        from openlibrary.utils import extract_numeric_id_from_olid

        # One batched read for every edition on the page. Prices change far
        # more often than bibliographic data, so this is read at request time
        # rather than indexed into Solr.
        #
        # Deliberately synchronous, on the event loop: `asyncio.to_thread`
        # would open a Postgres connection per pool thread, since web.py
        # holds them per thread. Becomes a real await with the async driver.
        #
        # This does not bound the method by page size. `get_many()` above is
        # uncapped for `providers` too; the endpoint's `limit` has no `le=`,
        # which is where that belongs and is not changed here.
        stored_by_edition: dict[int, list] = {}
        if "editions.opds_acquisitions" in prefixed_fields:
            edition_ids = []
            for doc in solr_result["response"]["docs"]:
                for ed_doc in doc.get("editions", {}).get("docs", []):
                    try:
                        numeric_id = int(extract_numeric_id_from_olid(ed_doc["key"]))
                    except ValueError, TypeError, IndexError, OverflowError:
                        continue
                    if 0 < numeric_id <= MAX_DB_INT:
                        edition_ids.append(numeric_id)
            if len(edition_ids) > MAX_EDITIONS_PER_QUERY:
                logger.warning(
                    "skipping acquisitions for a page of %d editions (cap %d); ask for a smaller limit",
                    len(edition_ids),
                    MAX_EDITIONS_PER_QUERY,
                )
                # Remove the field, all or nothing. It must come out of
                # `prefixed_fields`, which drives the weave below -- clearing
                # the ids alone still gives every document a list, built from
                # the synthesized half and missing every harvested price,
                # which a caller cannot tell from a book that has none.
                # Absent they can detect, and retry with a smaller `limit`.
                prefixed_fields.discard("editions.opds_acquisitions")
                edition_ids = []
            try:
                stored_by_edition = StoredAcquisition.get_by_editions(edition_ids)
            except Exception:
                # Same rule as the oversized page above, for the same
                # reason: a list without the harvested half reads as
                # complete.
                prefixed_fields.discard("editions.opds_acquisitions")
                logger.exception("failed to read acquisitions; returning results without the field")

        for doc in solr_result["response"]["docs"]:
            for field in prefixed_fields:
                prefix, field_name = field.split(".", 1)
                if prefix == "work":
                    pairs = [(doc, key_to_thing.get(doc["key"]))]
                else:
                    pairs = [(ed_doc, key_to_thing.get(ed_doc["key"])) for ed_doc in doc.get("editions", {}).get("docs", [])]

                for solr_doc, db_thing in pairs:
                    # Could be `None` if the record has been deleted and Solr not yet updated.
                    if not db_thing:
                        continue

                    if field_name == "opds_acquisitions":
                        solr_doc[field_name] = self._opds_acquisitions(solr_doc, cast("Edition", db_thing), stored_by_edition)
                        continue

                    val = getattr(db_thing, field_name)
                    if field_name == "providers":
                        ed = cast(Edition, db_thing)
                        solr_doc[field_name] = [acq.__dict__ for acq in get_acquisitions(solr_doc, ed)]
                    elif isinstance(val, infogami.infobase.client.Nothing):
                        continue
                    elif field_name == "description":
                        solr_doc[field_name] = val if isinstance(val, str) else val.value

    @staticmethod
    def _opds_acquisitions(solr_doc: dict, edition: Edition, stored_by_edition: dict[int, list]) -> list[dict]:
        """How this edition can be acquired, as OPDS2 acquisition links.

        Not every way: the Internet Archive synthesizes nothing unless the
        caller also requested `editions.ebook_access`, because IA reads it
        off the Solr document and `editions.fl` carries only the solr fields
        asked for. A documented requirement of the field, pinned by a test.

        One field, one format, one call. Previously a caller had to read
        `providers` for the providers Open Library synthesizes and a second
        field for the ones harvested from a registered feed, and reconcile the
        two shapes itself.

        Precedence is per provider: a harvested row wins over a synthesized
        one, because the feed is that provider's own statement of what it
        offers, while the synthesized version is our inference. Providers with
        no harvested row are coerced into OPDS2 and appended, so the absence of
        a feed is invisible to the caller.

        Deduplicated on the feed registry's spelling of the provider name --
        `book_providers` says `gutenberg` where the registry says
        `project_gutenberg`, and comparing the raw names would treat them as
        two providers and emit both.
        """
        from openlibrary.core.acquisitions import opds_links_for_edition, provider_acquisition_as_opds, provider_dedupe_key, synthesized_acquisitions
        from openlibrary.utils import extract_numeric_id_from_olid

        try:
            edition_id = int(extract_numeric_id_from_olid(solr_doc["key"]))
        except ValueError, TypeError, IndexError, OverflowError, KeyError:
            edition_id = None

        links = opds_links_for_edition(stored_by_edition.get(edition_id) or []) if edition_id else []
        # Canonicalize BOTH sides. Resolving only the synthesized one left the
        # comparison a case-sensitive exact match against raw database strings,
        # so a harvested row spelled "Lenny" or "standard-ebooks" deduped
        # against nothing and the edition showed the same acquisition twice.
        harvested = {provider_dedupe_key(link.get("provider_name")) for link in links}

        for trusted_name, acquisition in synthesized_acquisitions(solr_doc, edition):
            if provider_dedupe_key(trusted_name or acquisition.provider_name) in harvested:
                continue
            if coerced := provider_acquisition_as_opds(acquisition, trusted_name):
                links.append(coerced)
        return links


def lcc_transform(sf: luqum.tree.SearchField):
    # e.g. lcc:[NC1 TO NC1000] to lcc:[NC-0001.00000000 TO NC-1000.00000000]
    # for proper range search
    val = sf.children[0]
    if isinstance(val, luqum.tree.Range):
        normed_range = normalize_lcc_range(val.low.value, val.high.value)
        if normed_range:
            val.low.value, val.high.value = normed_range
    elif isinstance(val, luqum.tree.Word):
        if "*" in val.value and not val.value.startswith("*"):
            # Marshals human repr into solr repr
            # lcc:A720* should become A--0720*
            parts = val.value.split("*", 1)
            lcc_prefix = normalize_lcc_prefix(parts[0])
            val.value = (lcc_prefix or parts[0]) + "*" + parts[1]
        else:
            normed = short_lcc_to_sortable_lcc(val.value.strip('"'))
            if normed:
                val.value = normed
    elif isinstance(val, luqum.tree.Phrase):
        normed = short_lcc_to_sortable_lcc(val.value.strip('"'))
        if normed:
            val.value = f'"{normed}"'
    elif (
        isinstance(val, luqum.tree.Group) and isinstance(val.expr, luqum.tree.UnknownOperation) and all(isinstance(c, luqum.tree.Word) for c in val.expr.children)
    ):
        # treat it as a string
        normed = short_lcc_to_sortable_lcc(str(val.expr))
        if normed:
            if " " in normed:
                sf.expr = luqum.tree.Phrase(f'"{normed}"')
            else:
                sf.expr = luqum.tree.Word(f"{normed}*")
    else:
        logger.warning(f"Unexpected lcc SearchField value type: {type(val)}")


def ddc_transform(sf: luqum.tree.SearchField):
    val = sf.children[0]
    if isinstance(val, luqum.tree.Range):
        normed_range = normalize_ddc_range(val.low.value, val.high.value)
        if normed_range[0]:
            val.low.value = normed_range[0]
        if normed_range[1]:
            val.high.value = normed_range[1]
    elif isinstance(val, luqum.tree.Word) and val.value.endswith("*"):
        val.value = normalize_ddc_prefix(val.value[:-1]) + "*"
    elif isinstance(val, luqum.tree.Word):
        if normed := normalize_ddc(val.value):
            val.value = normed[0]
    elif isinstance(val, luqum.tree.Phrase):
        if normed := normalize_ddc(val.value.strip('"')):
            val.value = f'"{normed[0]}"'
    else:
        logger.warning(f"Unexpected ddc SearchField value type: {type(val)}")


def isbn_transform(sf: luqum.tree.SearchField):
    field_val = sf.children[0]
    if isinstance(field_val, luqum.tree.Word) and "*" not in field_val.value:
        isbn = normalize_isbn(field_val.value)
        if isbn:
            field_val.value = isbn
    else:
        logger.warning(f"Unexpected isbn SearchField value type: {type(field_val)}")


def pop_mlt_seed_keys(
    q_tree: luqum.tree.Item,
) -> tuple[luqum.tree.Item, list[str], bool]:
    """
    Strip any `like:<work>` clauses out of a work query, returning what's left of
    the tree, the work keys those clauses named, and whether there was a `like:`
    clause at all (which the caller needs in order to tell "no `like:` clause"
    apart from "a `like:` clause that named no valid work").

    `like:` isn't a solr field; it becomes a more-like-this query, whose
    local-params syntax can't be nested inside the edismax query the rest of the
    tree turns into, so it has to be lifted out and applied as its own clause.

    >>> pop_mlt_seed_keys(luqum_parser('like:OL123W'))[1:]
    (['/works/OL123W'], True)
    >>> str(pop_mlt_seed_keys(luqum_parser('like:OL123W'))[0])
    '*:*'
    >>> pop_mlt_seed_keys(luqum_parser(r'like:\\/works\\/OL123W'))[1]
    ['/works/OL123W']
    >>> tree, seeds, saw = pop_mlt_seed_keys(luqum_parser('like:(OL1W OR OL2W) language:eng'))
    >>> str(tree), seeds
    ('language:eng', ['/works/OL1W', '/works/OL2W'])
    >>> pop_mlt_seed_keys(luqum_parser('language:eng'))[1:]
    ([], False)
    >>> pop_mlt_seed_keys(luqum_parser('like:nonsense'))[1:]
    ([], True)
    """
    seed_keys: list[str] = []
    saw_like = False
    for node, parents in luqum_traverse(q_tree):
        if not isinstance(node, luqum.tree.SearchField) or node.name != "like":
            continue
        saw_like = True
        for val_node, _ in luqum_traverse(node.expr):
            if isinstance(val_node, (luqum.tree.Word, luqum.tree.Phrase)):
                # The value arrives escaped by process_user_query (`/` -> `\/`)
                # and possibly quoted, and may be either a full work key or a
                # bare OLID.
                raw = str(val_node.value).strip('"').replace("\\", "")
                if m := re_work_key.search(raw.upper()):
                    seed_keys.append(f"/works/{m.group(1)}")
                else:
                    # Don't raise: `like:` is user input reachable from any
                    # search box, and the caller renders this as "no results".
                    logger.warning("Ignoring like: value naming no work: %r", raw)
        try:
            luqum_remove_child(node, parents)
        except EmptyTreeError:
            # `like:` was the entire query; match everything and let the
            # more-like-this clause do the filtering.
            q_tree = luqum_parser("*:*")
    return q_tree, seed_keys, saw_like


def build_mlt_query(
    seed_key_params: list[str],
    seed_keys: list[str],
    overrides: dict[str, str] | None = None,
) -> str:
    """
    Build the solr clause that finds works similar to one or more seed works.

    Takes the names of the solr params holding the seed work keys, as well as the
    keys, so that the more-like-this queries themselves don't have to escape the
    keys into their nested query.

    `overrides` replaces individual MLT_LOCAL_PARAMS entries, so the tuning can
    be driven from the request (see SolrInternalsParams.mlt_overrides).

    >>> q = build_mlt_query(['mltSeed0'], ['/works/OL1W'])
    >>> print(q.replace(MLT_LOCAL_PARAMS['qf'], '<QF>'))
    (_query_:"{!mlt boost=false maxdf=2000000 maxqt=50 mindf=2000 mintf=1 qf='<QF>' v=$mltSeed0}" -key:("/works/OL1W"))
    >>> print(build_mlt_query(['mltSeed0'], ['/works/OL1W'], {'mintf': '4', 'qf': 'subject'}))
    (_query_:"{!mlt boost=false maxdf=2000000 maxqt=50 mindf=2000 mintf=4 qf=subject v=$mltSeed0}" -key:("/works/OL1W"))
    >>> print(build_mlt_query(['mltSeed0', 'mltSeed1'], ['/works/OL1W', '/works/OL2W'])[-53:])
    v=$mltSeed1}") -key:("/works/OL1W" OR "/works/OL2W"))
    """
    params = {**MLT_LOCAL_PARAMS, **(overrides or {})}
    local_params = " ".join(f"{k}='{v}'" if " " in v else f"{k}={v}" for k, v in sorted(params.items()))
    clauses = [f'_query_:"{{!mlt {local_params} v=${param}}}"' for param in seed_key_params]
    # Multiple seeds are a union: a work similar to any of them matches, and one
    # similar to several of them scores higher.
    similar = clauses[0] if len(clauses) == 1 else "(" + " OR ".join(clauses) + ")"
    # Each more-like-this query only drops its own seed, so with several seeds
    # every seed still matches via the other seeds' clauses. Exclude them all.
    excluded = " OR ".join(f'"{key}"' for key in seed_keys)
    return f"({similar} -key:({excluded}))"


def get_fulltext_min():
    is_printdisabled = req_context.get().print_disabled
    return "printdisabled" if is_printdisabled else "borrowable"
