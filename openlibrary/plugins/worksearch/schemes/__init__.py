import logging
import typing
from collections.abc import Callable
from types import MappingProxyType

from luqum.exceptions import ParseError
from luqum.tree import SearchField

from openlibrary.solr.query_utils import (
    escape_unknown_fields,
    fully_escape_query,
    luqum_parser,
    luqum_traverse,
)
from openlibrary.utils.request_context import get_request_lang

if typing.TYPE_CHECKING:
    import luqum.tree

    from openlibrary.fastapi.models import SolrInternalsParams


logger = logging.getLogger("openlibrary.worksearch")


class InvalidSearchQueryError(Exception):
    """The user's query can't be turned into a valid Solr query. The message is shown to the user."""


class SearchScheme:
    # Set of queries that define the universe of this scheme
    universe: frozenset[str]
    # All actual solr fields that can be in a user query
    all_fields: frozenset[str]
    # Fields that can be read, but which aren't stored in solr
    non_solr_fields: frozenset[str]
    # These fields are fetched for facets and can also be url params
    facet_fields: frozenset[str]
    # Mapping of user-only fields to solr fields
    field_name_map: MappingProxyType[str, str]
    # Mapping of user sort to solr sort
    sorts: MappingProxyType[str, str | Callable[[], str]]
    # Default
    default_fetched_fields: frozenset[str]
    # Fields that should be rewritten
    facet_rewrites: MappingProxyType[tuple[str, str], str | Callable[[], str]]
    # Language of user
    lang: str

    def __init__(self, lang: str | None = None):
        self.lang = lang or get_request_lang()

    def is_search_field(self, field: str):
        return field in self.all_fields or field in self.field_name_map

    def canonical_field_name(self, field: str) -> str | None:
        """
        The schema field a user-typed search field refers to, or None if it
        isn't searchable. Matching is case-insensitive and unprefixed aliases in
        `field_name_map` are resolved, e.g. "ISBN" -> "isbn", "AUTHOR" -> "author_name".
        Prefixed fields are only lowercased: "Work.Author" -> "work.author".
        """
        lowered = field.lower()
        if lowered in self.field_name_map:
            return self.field_name_map[lowered]
        if self.is_search_field(lowered):
            return lowered
        return None

    def process_user_sort(self, user_sort: str) -> str:
        """
        Convert a user-provided sort to a solr sort

        >>> from openlibrary.plugins.worksearch.schemes.works import WorkSearchScheme
        >>> scheme = WorkSearchScheme()
        >>> scheme.process_user_sort('editions')
        'edition_count desc'
        >>> scheme.process_user_sort('editions, new')
        'edition_count desc,first_publish_year desc'
        >>> scheme.process_user_sort('random')
        'random_1 asc'
        >>> scheme.process_user_sort('random_custom_seed')
        'random_1_custom_seed asc'
        >>> scheme.process_user_sort('random_custom_seed desc')
        'random_1_custom_seed desc'
        >>> scheme.process_user_sort('random_custom_seed asc')
        'random_1_custom_seed asc'
        """

        def process_individual_sort(sort: str) -> str:
            if sort.startswith(("random_", "random.hourly_", "random.daily_")):
                # Allow custom randoms; so anything random_* is allowed
                # Also Allow custom time randoms to allow carousels with overlapping
                # books to have a fresh ordering when on the same collection
                sort_order: str | None = None
                if " " in sort:
                    sort, sort_order = sort.split(" ", 1)
                random_type, random_seed = sort.split("_", 1)
                solr_sort = self.sorts[random_type]
                solr_sort_str = solr_sort() if callable(solr_sort) else solr_sort
                solr_sort_field, solr_sort_order = solr_sort_str.split(" ", 1)
                sort_order = sort_order or solr_sort_order
                return f"{solr_sort_field}_{random_seed} {sort_order}"
            else:
                solr_sort = self.sorts[sort]
                return solr_sort() if callable(solr_sort) else solr_sort

        return ",".join(process_individual_sort(s.strip()) for s in user_sort.split(","))

    def process_user_query(self, q_param: str) -> str:
        if q_param == "*:*":
            # This is a special solr syntax; don't process
            return q_param
        if not q_param.strip():
            return ""

        try:
            q_param = escape_unknown_fields(
                (
                    # Solr 4+ has support for regexes (eg `key:/foo.*/`)! But for now,
                    # let's not expose that and escape all '/'. Otherwise
                    # `key:/works/OL1W` is interpreted as a regex.
                    q_param.strip()
                    .replace("/", "\\/")
                    # Also escape unexposed lucene features
                    .replace("?", "\\?")
                    .replace("~", "\\~")
                ),
                lambda field: self.canonical_field_name(field) is not None,
                lower=False,
            )
            q_tree = luqum_parser(q_param)
        except ParseError as e:
            # Malformed user input, not a server problem; fall back to escaping it
            logger.debug("Invalid lucene query: %s", e)
            # Escape everything we can
            q_tree = luqum_parser(fully_escape_query(q_param))

        # Rewrite the fields that passed validation above to their schema names,
        # so Solr and transform_user_query only ever see canonical names.
        for node, _ in luqum_traverse(q_tree):
            if isinstance(node, SearchField) and (name := self.canonical_field_name(node.name)):
                node.name = name

        q_tree = self.transform_user_query(q_param, q_tree)
        return str(q_tree)

    def transform_user_query(
        self,
        user_query: str,
        q_tree: luqum.tree.Item,
    ) -> luqum.tree.Item:
        return q_tree

    def build_q_from_params(self, params: dict) -> str | None:
        return None

    def q_to_solr_params(
        self,
        q: str,
        solr_fields: set[str],
        cur_solr_params: list[tuple[str, str]],
        highlight: bool = False,
        solr_internals_params: SolrInternalsParams | None = None,
    ) -> list[tuple[str, str]]:
        return [("q", q)]

    def add_non_solr_fields(self, solr_fields: set[str], solr_result: dict) -> None:
        raise NotImplementedError
