from __future__ import annotations

"""Basic tests for the FastAPI search endpoint."""

import json
from typing import TYPE_CHECKING, get_args
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import urlencode

import httpx2
import pytest

from openlibrary.book_providers import Acquisition
from openlibrary.fastapi.search import HYDRATION_MAX_LIMIT, FacetField, PublicQueryOptions, _availability_matches
from openlibrary.plugins.worksearch.code import SearchResponse, WorkSearchScheme
from openlibrary.plugins.worksearch.schemes.authors import AuthorSearchScheme
from openlibrary.plugins.worksearch.schemes.editions import EditionSearchScheme
from openlibrary.plugins.worksearch.schemes.lists import ListSearchScheme
from openlibrary.utils.request_context import create_context_for_script, req_context

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

    from openlibrary.plugins.worksearch.schemes import SearchScheme


@pytest.fixture
def client(fastapi_client):
    """Alias for backward compatibility with existing tests."""
    # TODO: refactor to remove this fixture before merging
    return fastapi_client


@pytest.fixture
def mock_work_search(mock_work_search_async):
    """Alias for backward compatibility with existing tests."""
    # TODO: refactor to remove this fixture before merging
    return mock_work_search_async


def search(client, **params):
    """Helper function to make search requests with query parameters.

    This helper provides a cleaner interface for making search requests
    by accepting keyword arguments directly instead of building URL strings.
    """
    query_string = urlencode(params, doseq=True)
    return client.get(f"/search.json?{query_string}")


class TestSearchEndpoint:
    """Tests for the /search.json endpoint."""

    def test_search_uses_query_param(self, client, mock_work_search):
        """Test that the search endpoint uses the 'q' query parameter."""
        response = search(client, q="lord of the rings")

        assert response.status_code == 200
        data = response.json()

        # Verify the response contains the query
        assert data["q"] == "lord of the rings"
        assert "docs" in data
        assert "numFound" in data

        # Verify work_search_async was called with the query
        mock_work_search.assert_called_once()
        call_args = mock_work_search.call_args
        query_arg = call_args[0][0]  # First positional argument
        assert query_arg["q"] == "lord of the rings"

    def test_query_param_takes_precedence_over_individual_params(self, client, mock_work_search):
        """If both 'query=' and individual params are sent, 'query=' wins completely."""
        response = search(
            client,
            query=json.dumps({"title": "Override"}),
            title="Should be ignored",
            author_key=["OL999A"],
        )
        assert response.status_code == 200
        query_dict = mock_work_search.call_args[0][0]
        assert query_dict == {"title": "Override"}

    @pytest.mark.parametrize(
        ("query_dict", "description"),
        [
            # Simple query with just 'q'
            ({"q": "python programming"}, "simple q param"),
            # Query with multiple fields
            (
                {"q": "fantasy", "author": "Tolkien", "title": "Ring"},
                "multiple fields",
            ),
            # Query with list values
            (
                {"author_key": ["OL1A", "OL2A"], "subject": "fiction"},
                "list values",
            ),
            # Query with boolean fields
            ({"q": "open access", "has_fulltext": True}, "boolean fields"),
            # Query with numeric fields
            ({"q": "history", "first_publish_year": 1990}, "numeric fields"),
        ],
    )
    def test_query_param_parsing(self, client, mock_work_search, query_dict, description):
        """Test that the 'query' JSON parameter is correctly parsed and passed to work_search_async.

        When the 'query' parameter is specified, it should be JSON-decoded and passed
        directly as the first positional argument to work_search_async, bypassing
        the individual query parameter parsing.
        """

        response = search(client, query=json.dumps(query_dict))

        assert response.status_code == 200, f"Failed for case: {description}"
        mock_work_search.assert_called_once()

        # Verify the query dict is passed as the first positional argument
        call_args = mock_work_search.call_args
        actual_query = call_args[0][0]
        assert actual_query == query_dict, f"Query mismatch for case: {description}"

    @pytest.mark.parametrize(
        "invalid_json",
        [
            "{not valid json}",
            '{"unclosed": "brace"',
            "{'single': 'quotes'}",  # JSON requires double quotes
            "just a string",
            "[1, 2, 3",  # unclosed array
        ],
    )
    def test_query_param_invalid_json(self, client, mock_work_search, invalid_json):
        """Test that invalid JSON in the 'query' parameter returns an error.

        When the 'query' parameter contains malformed JSON, the endpoint should
        return an error response rather than crashing.
        """
        response = search(client, query=invalid_json)

        # Should return a 422 validation error for invalid JSON
        assert response.status_code == 422
        mock_work_search.assert_not_called()

    @pytest.mark.parametrize(
        ("params", "expected_kwargs"),
        [
            (
                # It's useful to have limit zero so we can get the total number of results without getting results
                {"q": "test", "limit": 0},
                {"page": 1, "limit": 0, "offset": None},
            ),
            (
                {"q": "test", "page": 3, "limit": 10},
                {"page": 3, "limit": 10, "offset": None},
            ),
            (
                {"q": "test", "offset": 50, "limit": 25},
                {"offset": 50, "limit": 25, "page": None},
            ),
            (
                {"q": "test", "page": 5, "offset": 30, "limit": 10},
                {"offset": 30, "limit": 10, "page": None},
            ),
            (
                {"q": "test"},
                {"limit": 100, "page": 1, "offset": None},
            ),
        ],
    )
    def test_pagination_variants(self, client, mock_work_search, params, expected_kwargs):
        """Test pagination behavior for various query parameter combinations.

        The mock is configured to return a generic successful response; the focus is on
        verifying that ``work_search_async`` receives the correct pagination arguments.
        """
        response = search(client, **params)
        assert response.status_code == 200

        mock_work_search.assert_called_once()
        call_kwargs = mock_work_search.call_args[1]
        for key, expected in expected_kwargs.items():
            assert call_kwargs.get(key) == expected

    def test_response_includes_metadata(self, client, mock_work_search):
        """Test that the response includes expected metadata fields."""

        response = search(client, q="test", offset=10)

        assert response.status_code == 200
        data = response.json()

        # Verify metadata fields are present
        assert "documentation_url" in data
        assert data["documentation_url"] == "https://openlibrary.org/dev/docs/api/search"
        assert "q" in data
        assert data["q"] == "test"
        assert "offset" in data
        assert data["offset"] == 10
        assert "docs" in data
        # Verify docs is at the end (last key)
        assert list(data.keys())[-1] == "docs"

    @pytest.mark.parametrize(
        "params",
        [
            {"limit": -1},
            {"offset": -1},
            {"page": 0},
        ],
    )
    def test_pagination_validation_errors(self, client, mock_work_search, params):
        """Test validation errors for invalid pagination parameters."""
        response = search(client, q="test", **params)

        # Should return a validation error
        assert response.status_code == 422

    @pytest.mark.parametrize(
        ("params", "key_to_check", "expected_value"),
        [
            # Case 1: publisher should pass as a string
            ({"publisher": "Lab of Thought"}, "publisher", "Lab of Thought"),
            # Case 2: has_fulltext should pass as a boolean
            ({"has_fulltext": "true"}, "has_fulltext", "true"),
            ({"has_fulltext": "false"}, "has_fulltext", "false"),
        ],
    )
    def test_search_parameter_types(self, client, mock_work_search, params, key_to_check, expected_value):
        """Test that specific parameters are passed down with the correct types."""

        # Add a required 'q' param to satisfy potential validation, then merge with params
        response = search(client, q="test", **params)

        assert response.status_code == 200
        mock_work_search.assert_called_once()

        # Get the query dictionary passed to the mock
        query_arg = mock_work_search.call_args[0][0]

        assert key_to_check in query_arg
        assert query_arg[key_to_check] == expected_value

    def test_arbitrary_query_params_not_passed_down(self, client, mock_work_search):
        """Test that arbitrary query parameters like osp_count_fake are NOT passed down."""

        # Make a request with osp_count_fake parameter
        response = search(client, q="test", osp_count_fake="5")

        assert response.status_code == 200

        # Verify work_search_async was called
        mock_work_search.assert_called_once()
        call_args = mock_work_search.call_args

        # The query dict should NOT contain the osp_count_fake parameter
        query_arg = call_args[0][0]  # First positional argument
        assert "osp_count_fake" not in query_arg
        assert query_arg["q"] == "test"

    @pytest.mark.parametrize("sort_option", ["", "rating desc", "editions, new", "random_seed desc", "random.daily_seed,key"])
    def test_sort_is_forwarded(self, client, mock_work_search, sort_option):
        response = search(client, q="test", sort=sort_option)

        assert response.status_code == 200
        assert mock_work_search.call_args.kwargs["sort"] == sort_option

    @pytest.mark.parametrize("sort_option", ["ratings_count desc", "editions desc", "new,bogus", "new,"])
    def test_unsupported_sort_is_rejected(self, client, mock_work_search, sort_option):
        response = search(client, q="test", sort=sort_option)

        assert response.status_code == 422
        assert "Valid options are: editions, old, new" in response.text
        mock_work_search.assert_not_called()

    @pytest.mark.parametrize("sort_option", ["old", "new", "title", "ebook_access"])
    def test_editions_sort_is_forwarded(self, client, mock_work_search, sort_option):
        """Documented editions.sort must reach work_search_async."""
        response = search(client, q="test", **{"editions.sort": sort_option})

        assert response.status_code == 200
        mock_work_search.assert_called_once()
        query_arg = mock_work_search.call_args[0][0]
        assert query_arg["editions.sort"] == sort_option

    def test_editions_sort_invalid_is_rejected(self, client, mock_work_search):
        """An unknown editions.sort is a 422, same as sort on /search/editions.json."""
        response = search(client, q="test", **{"editions.sort": "bogus"})

        assert response.status_code == 422
        mock_work_search.assert_not_called()

    def test_editions_sort_empty_is_omitted(self, client, mock_work_search):
        """An empty editions.sort is left out so Solr keeps its default edition ordering."""
        response = search(client, q="test", **{"editions.sort": ""})

        assert response.status_code == 200
        assert "editions.sort" not in mock_work_search.call_args[0][0]

    def test_multiple_author_keys(self, client, mock_work_search):
        """Test that multiple author_key parameters are parsed correctly.
        Supporting multiple keys from query params isn't the default so this is important to check.
        """

        response = search(client, author_key=["OL1A", "OL2A"])

        assert response.status_code == 200
        mock_work_search.assert_called_once()
        call_args = mock_work_search.call_args
        query_arg = call_args[0][0]
        assert "author_key" in query_arg
        assert query_arg["author_key"] == ["OL1A", "OL2A"]

    def test_author_facet_filters_like_author_key(self, client):
        """author_facet is documented as an alias for author_key, so it must reach Solr
        as an author_key filter instead of being dropped."""
        solr_response = httpx2.Response(200, json={"response": {"numFound": 0, "numFoundExact": True, "start": 0, "docs": []}})
        # The search reads solr_editions off req_context, which the test client never populates.
        token = req_context.set(create_context_for_script())
        try:
            with (
                # Only set from config at startup; nothing is sent there since the request is mocked.
                patch("openlibrary.plugins.worksearch.code.solr_select_url", "http://solr/select", create=True),
                patch("openlibrary.plugins.worksearch.code.execute_solr_query_async", return_value=solr_response) as solr,
            ):
                response = search(client, q="tolkien", author_facet="OL26320A")
        finally:
            req_context.reset(token)

        assert response.status_code == 200
        fqs = [value for call in solr.call_args_list for key, value in call.args[1] if key == "fq"]
        assert 'author_key:"OL26320A"' in fqs

    @pytest.mark.parametrize(
        ("q_value", "expected_status", "expected_message"),
        [
            (None, 200, None),  # q is optional
            ("python", 200, None),  # valid
            ("lord", 200, None),  # valid
            ("ab", 422, "Query too short, must be at least 3 characters"),  # too short
            ("a", 422, "Query too short, must be at least 3 characters"),  # too short
            ("the", 422, "Invalid query; the following queries are not allowed: the"),  # blocked word
            ("THE", 422, "Invalid query; the following queries are not allowed: the"),  # blocked word (case-insensitive)
            ("the hobbit", 200, None),  # "the" allowed when not alone
        ],
    )
    def test_q_param_validation(self, client, mock_work_search, q_value, expected_status, expected_message):
        """Test that the 'q' parameter is optional, ≥3 chars when present, and not exactly 'the'."""
        params = {} if q_value is None else {"q": q_value}
        response = search(client, **params)

        assert response.status_code == expected_status

        if expected_status == 200:
            mock_work_search.assert_called_once()
        else:
            mock_work_search.assert_not_called()
            assert response.json()["detail"] == [
                {
                    "type": "value_error",
                    "loc": ["query", "q"],
                    "msg": expected_message,
                    "input": q_value,
                    "ctx": {"message": expected_message},
                }
            ]

    @pytest.mark.parametrize(
        ("params", "expected_fields"),
        [
            # No fields param: should use default fields
            ({"q": "test"}, sorted(WorkSearchScheme.default_fetched_fields)),
            # Single field as comma-separated string
            ({"q": "test", "fields": "title"}, ["title"]),
            # Multiple fields as comma-separated string
            (
                {"q": "test", "fields": "title,author_name,key"},
                ["title", "author_name", "key"],
            ),
            # Fields with spaces (edge case)
            ({"q": "test", "fields": "title, author_name"}, ["title", "author_name"]),
        ],
    )
    def test_fields_passed_as_list(self, client, mock_work_search, params, expected_fields):
        """Test that the 'fields' parameter is always passed as a list to work_search_async.

        This ensures that comma-separated field strings are properly split into lists,
        and that default fields are used when no fields parameter is provided.
        """
        response = search(client, doseq=False, **params)

        assert response.status_code == 200
        mock_work_search.assert_called_once()
        call_kwargs = mock_work_search.call_args[1]

        assert "fields" in call_kwargs
        assert isinstance(call_kwargs["fields"], list)
        assert call_kwargs["fields"] == expected_fields


def test_public_api_params():
    """
    This test is to ensure that public_api_params doesn't get out of sync with what is in the endpoint.
    If this test is failing, then you probably need to update the other model with the difference
    """
    for param in WorkSearchScheme.public_api_params:
        assert param in PublicQueryOptions.model_fields


class TestOpenAPIDocumentation:
    """Tests to verify OpenAPI documentation is generated correctly."""

    def test_openapi_contains_search_endpoint(self, client):
        """Test that the OpenAPI spec contains the /search.json endpoint."""
        response = client.get("/openapi.json")
        assert response.status_code == 200
        openapi = response.json()

        assert "paths" in openapi
        assert "/search.json" in openapi["paths"]

    @pytest.mark.parametrize(
        ("path", "name", "scheme"),
        [
            ("/search.json", "sort", WorkSearchScheme),
            ("/search.json", "editions.sort", EditionSearchScheme),
            ("/search/editions.json", "sort", EditionSearchScheme),
            ("/search/lists.json", "sort", ListSearchScheme),
            ("/search/authors.json", "sort", AuthorSearchScheme),
        ],
    )
    def test_sort_parameters_document_their_options(self, client: TestClient, path: str, name: str, scheme: type[SearchScheme]):
        """Each *SortOption exists to validate `sort` and document its options as an enum."""
        openapi = client.get("/openapi.json").json()

        schema = {p["name"]: p for p in openapi["paths"][path]["get"]["parameters"]}[name]["schema"]
        # An optional parameter nests its schema beside a null type.
        enum = next(s["enum"] for s in schema.get("anyOf", [schema]) if "enum" in s)

        assert enum == [*scheme.sorts, ""]

    def test_openapi_parameters_have_descriptions(self, client):
        """Test that query parameters in the OpenAPI spec have descriptions.

        This test verifies that the descriptions we define in our Pydantic models
        are correctly propagated to the OpenAPI schema.
        """
        response = client.get("/openapi.json")
        openapi = response.json()

        search_endpoint = openapi["paths"]["/search.json"]["get"]
        parameters = search_endpoint.get("parameters", [])

        # Build a dict of parameter name -> parameter info for easier testing
        params_by_name = {p["name"]: p for p in parameters}

        # Check that specific parameters have descriptions
        expected_descriptions = {
            "fields": "The fields to return.",
            "query": "A full JSON encoded solr query.",
            "sort": "The sort order of results.",
            "spellcheck_count": "The number of spellcheck suggestions.",
        }

        for param_name, expected_desc in expected_descriptions.items():
            assert param_name in params_by_name, f"Parameter '{param_name}' not found in OpenAPI spec"
            param = params_by_name[param_name]
            # Check both top-level description and schema description
            actual_desc = param.get("description") or param.get("schema", {}).get("description")
            assert actual_desc == expected_desc, f"Parameter '{param_name}' has description '{actual_desc}', expected '{expected_desc}'"

    def test_debug_openapi_structure(self, client):
        """Debug test to see the actual OpenAPI structure for search endpoint parameters."""
        response = client.get("/openapi.json")
        openapi = response.json()

        search_endpoint = openapi["paths"]["/search.json"]["get"]
        parameters = search_endpoint.get("parameters", [])

        print("\n\n=== OpenAPI Parameters for /search.json ===")
        # Only print the parameters we care about for descriptions
        for param in parameters:
            if param["name"] in [
                "fields",
                "query",
                "sort",
                "spellcheck_count",
                "limit",
            ]:
                print(f"\n{param['name']}:")
                print(f"  top-level description: {param.get('description')}")
                print(f"  schema description: {param.get('schema', {}).get('description')}")
                print(f"  schema default: {param.get('schema', {}).get('default')}")

        # This test always passes - it's just for debug output
        assert True


class TestSearchFacetsEndpoint:
    """Tests for the /search/facets.json endpoint."""

    @pytest.fixture(autouse=True)
    def req_context_defaults(self):
        """The endpoint reads solr_editions off req_context, which the test
        client never populates (conftest patches out set_context_from_fastapi)."""
        token = req_context.set(create_context_for_script())
        yield
        req_context.reset(token)

    def test_requires_field_param(self, fastapi_client, mock_run_solr_query_async):
        response = fastapi_client.get("/search/facets.json?q=tolkien")
        # FastAPI enforces required + min_length=1 on `field`, returns 422 when absent
        assert response.status_code == 422
        detail = response.json()["detail"]
        assert any("field" in err["loc"] for err in detail)

    def test_rejects_invalid_field(self, fastapi_client, mock_run_solr_query_async):
        response = fastapi_client.get("/search/facets.json?field=notafield&q=tolkien")
        # FastAPI validates FacetField Literal and returns 422 for unknown values
        assert response.status_code == 422
        detail = response.json()["detail"]
        assert any(err.get("input") == "notafield" for err in detail)

    def test_returns_facet_values_for_single_field(self, fastapi_client, mock_run_solr_query_async):
        response = fastapi_client.get("/search/facets.json?field=language&q=lord+of+the+rings")
        assert response.status_code == 200
        data = response.json()
        assert "language" in data
        values = data["language"]
        assert len(values) > 0
        assert all("value" in v and "count" in v and "label" in v for v in values)
        assert values[0] == {"value": "eng", "label": "English", "count": 665}

    def test_filters_zero_count_values(self, fastapi_client, mock_run_solr_query_async):
        response = fastapi_client.get("/search/facets.json?field=language&q=tolkien")
        assert response.status_code == 200
        data = response.json()
        # "Latin" (code "lat") has count=0 in the mock — must not appear
        assert not any(v["value"] == "lat" for v in data["language"])
        assert all(v["count"] > 0 for v in data["language"])

    def test_returns_multiple_fields(self, fastapi_client, mock_run_solr_query_async):
        response = fastapi_client.get("/search/facets.json?field=language&field=subject_facet&q=tolkien")
        assert response.status_code == 200
        data = response.json()
        assert "language" in data
        assert "subject_facet" in data

    def test_author_facet_key_maps_to_author_facet(self, fastapi_client, mock_run_solr_query_async):
        """Response key should be 'author_facet' even though Solr returns 'author_key' internally."""
        response = fastapi_client.get("/search/facets.json?field=author_facet&q=tolkien")
        assert response.status_code == 200
        data = response.json()
        assert "author_facet" in data
        assert "author_key" not in data
        assert data["author_facet"] == [{"value": "OL9A", "label": "J.R.R. Tolkien", "count": 123}]

    def test_forwards_list_filters_to_solr(self, fastapi_client, mock_run_solr_query_async):
        """Repeated list-valued filters must reach the Solr query.

        Under `Depends()` FastAPI bound the params model but dropped every list field,
        so counts silently ignored the language/subject/author filters the page had on.
        """
        fastapi_client.get("/search/facets.json?field=language&q=tolkien&subject_facet=Fiction&subject_facet=Fantasy&author_key=OL9A")
        solr_query = mock_run_solr_query_async.call_args.args[1]
        assert solr_query["subject_facet"] == ["Fiction", "Fantasy"]
        assert solr_query["author_key"] == ["OL9A"]

    def test_field_is_not_forwarded_as_a_filter(self, fastapi_client, mock_run_solr_query_async):
        """`field` selects what to count; it is not part of the search context."""
        fastapi_client.get("/search/facets.json?field=language&q=tolkien")
        assert "field" not in mock_run_solr_query_async.call_args.args[1]

    def test_requests_editions_block_join(self, fastapi_client, mock_run_solr_query_async):
        """Counts must be faceted over the same result set the page renders.

        The edition block-join in WorkSearchScheme only kicks in when `editions`
        is among the requested fields; without it the facets are counted over a
        wider set of works than /search shows.
        """
        fastapi_client.get("/search/facets.json?field=language&q=lord")
        kwargs = mock_run_solr_query_async.call_args.kwargs
        assert "editions" in kwargs["fields"]
        assert mock_run_solr_query_async.call_args.args[0].solr_editions is True

    def test_empty_query_returns_valid_response(self, fastapi_client, mock_run_solr_query_async):
        """No q param should still return a valid (unfiltered) facet list."""
        response = fastapi_client.get("/search/facets.json?field=language")
        assert response.status_code == 200
        assert "language" in response.json()

    def test_facet_field_literal_matches_scheme(self):
        """FacetField Literal must stay in sync with WorkSearchScheme.facet_fields.

        Guards against drift: if a facet field is added/removed upstream, this
        fails so the endpoint doesn't silently 422 on (or miss) it.
        """
        assert set(get_args(FacetField)) == WorkSearchScheme.facet_fields


class TestSearchInsideEndpoint:
    @pytest.fixture
    def languages(self, monkeypatch):
        # resolve_language needs a site context these tests lack.
        monkeypatch.setattr(
            "openlibrary.fastapi.search.resolve_language",
            lambda values: ("ger", "German") if values else None,
        )

    def test_defaults(self, fastapi_client, mock_fulltext_search_async, languages):
        response = fastapi_client.get("/search/inside.json?q=hello")
        assert response.status_code == 200
        mock_fulltext_search_async.assert_called_once_with(
            "hello", page=1, offset=None, limit=20, js=True, facets=True, readable=False, phrase=True, language=None
        )

    def test_facets_can_be_disabled(self, fastapi_client, mock_fulltext_search_async, languages):
        response = fastapi_client.get("/search/inside.json?q=hello&facets=false&limit=3")
        assert response.status_code == 200
        mock_fulltext_search_async.assert_called_once_with(
            "hello", page=1, offset=None, limit=3, js=True, facets=False, readable=False, phrase=True, language=None
        )

    def test_filters_reach_the_search_not_the_query(self, fastapi_client, mock_fulltext_search_async, languages):
        """Language goes out as the FTS name ("German"), not the URL's MARC code."""
        response = fastapi_client.get("/search/inside.json?q=hello&readable=true&language=ger")
        assert response.status_code == 200
        mock_fulltext_search_async.assert_called_once_with(
            "hello", page=1, offset=None, limit=20, js=True, facets=True, readable=True, phrase=True, language="German"
        )

    def test_unphrased_query_reaches_the_search(self, fastapi_client, mock_fulltext_search_async, languages):
        response = fastapi_client.get("/search/inside.json?q=argentina+brazil&phrase=false")
        assert response.status_code == 200
        mock_fulltext_search_async.assert_called_once_with(
            "argentina brazil", page=1, offset=None, limit=20, js=True, facets=True, readable=False, phrase=False, language=None
        )

    def test_limit_cap_accepts_max_allowed(self, fastapi_client, mock_fulltext_search_async, languages):
        response = fastapi_client.get("/search/inside.json?q=hello&limit=100")
        assert response.status_code == 200
        mock_fulltext_search_async.assert_called_once_with(
            "hello", page=1, offset=None, limit=100, js=True, facets=True, readable=False, phrase=True, language=None
        )

    def test_limit_cap_rejects_over_max(self, fastapi_client, mock_fulltext_search_async, languages):
        response = fastapi_client.get("/search/inside.json?q=hello&limit=101")
        assert response.status_code == 422


class TestEditionSearchEndpoint:
    """Tests for the /search/editions.json endpoint."""

    def test_returns_200_with_query(self, fastapi_client, mock_edition_solr_query):
        response = fastapi_client.get("/search/editions.json?q=harry+potter")
        assert response.status_code == 200
        data = response.json()
        assert "numFound" in data
        assert "num_found" in data
        assert "docs" in data
        assert "q" in data
        assert data["q"] == "harry potter"

    def test_returns_200_without_query(self, fastapi_client, mock_edition_solr_query):
        response = fastapi_client.get("/search/editions.json")
        assert response.status_code == 200
        data = response.json()
        assert "numFound" in data
        assert "num_found" in data
        assert "docs" in data
        assert data["q"] == ""

    def test_work_key_filter_passed_to_solr_with_work_path(self, fastapi_client, mock_edition_solr_query):
        response = fastapi_client.get("/search/editions.json?work_key=/works/OL82536W")
        assert response.status_code == 200
        call_kwargs = mock_edition_solr_query.call_args[1]
        extra = call_kwargs.get("extra_params") or []
        assert any('work_key:"OL82536W"' in v for _, v in extra)

    def test_work_key_filter_passed_to_solr_with_olid(self, fastapi_client, mock_edition_solr_query):
        response = fastapi_client.get("/search/editions.json?work_key=OL82536W")
        assert response.status_code == 200
        call_kwargs = mock_edition_solr_query.call_args[1]
        extra = call_kwargs.get("extra_params") or []
        assert any('work_key:"OL82536W"' in v for _, v in extra)

    def test_endpoint_in_openapi_spec(self, fastapi_client):
        response = fastapi_client.get("/openapi.json")
        assert response.status_code == 200
        openapi = response.json()
        assert "/search/editions.json" in openapi["paths"]

    @pytest.mark.parametrize("sort_option", ["new", "old"])
    def test_sort_parameter_valid(self, fastapi_client, mock_edition_solr_query, sort_option):
        response = fastapi_client.get(f"/search/editions.json?sort={sort_option}")
        assert response.status_code == 200
        call_kwargs = mock_edition_solr_query.call_args[1]
        assert call_kwargs.get("sort") == sort_option

    def test_sort_parameter_invalid(self, fastapi_client, mock_edition_solr_query):
        response = fastapi_client.get("/search/editions.json?sort=invalid_sort_option")
        assert response.status_code == 422

    def test_pagination_parameters(self, fastapi_client, mock_edition_solr_query):
        response = fastapi_client.get("/search/editions.json?limit=10&page=2")
        assert response.status_code == 200
        call_kwargs = mock_edition_solr_query.call_args[1]
        assert call_kwargs.get("rows") == 10
        assert call_kwargs.get("page") == 2

    def test_fields_parameter_parsing(self, fastapi_client, mock_edition_solr_query):
        response = fastapi_client.get("/search/editions.json?fields=key,title,isbn")
        assert response.status_code == 200
        call_kwargs = mock_edition_solr_query.call_args[1]
        assert call_kwargs.get("fields") == ["key", "title", "isbn"]

    @staticmethod
    def _extra_fqs(mock) -> list[str]:
        """The fq values passed to run_solr_query_async for the last call."""
        return [v for k, v in (mock.call_args[1].get("extra_params") or []) if k == "fq"]

    def test_single_language_filter_compiles_to_fq(self, fastapi_client, mock_edition_solr_query):
        response = fastapi_client.get("/search/editions.json?language=eng")
        assert response.status_code == 200
        assert 'language:("eng")' in self._extra_fqs(mock_edition_solr_query)

    def test_multiple_languages_or_within_field(self, fastapi_client, mock_edition_solr_query):
        response = fastapi_client.get("/search/editions.json?language=eng&language=spa")
        assert response.status_code == 200
        assert 'language:("eng" OR "spa")' in self._extra_fqs(mock_edition_solr_query)

    def test_ebook_access_filter_compiles_to_fq(self, fastapi_client, mock_edition_solr_query):
        response = fastapi_client.get("/search/editions.json?ebook_access=public&ebook_access=borrowable")
        assert response.status_code == 200
        assert 'ebook_access:("public" OR "borrowable")' in self._extra_fqs(mock_edition_solr_query)

    def test_invalid_ebook_access_is_422(self, fastapi_client, mock_edition_solr_query):
        """An ebook_access value outside the EbookAccess enum is rejected — the red-first control."""
        response = fastapi_client.get("/search/editions.json?ebook_access=bogus")
        assert response.status_code == 422

    def test_has_fulltext_true_compiles_to_fq(self, fastapi_client, mock_edition_solr_query):
        response = fastapi_client.get("/search/editions.json?has_fulltext=true")
        assert response.status_code == 200
        assert "has_fulltext:true" in self._extra_fqs(mock_edition_solr_query)

    def test_has_fulltext_false_compiles_to_fq(self, fastapi_client, mock_edition_solr_query):
        response = fastapi_client.get("/search/editions.json?has_fulltext=false")
        assert response.status_code == 200
        assert "has_fulltext:false" in self._extra_fqs(mock_edition_solr_query)

    def test_invalid_has_fulltext_is_422(self, fastapi_client, mock_edition_solr_query):
        response = fastapi_client.get("/search/editions.json?has_fulltext=maybe")
        assert response.status_code == 422

    def test_filters_compose_as_separate_fqs(self, fastapi_client, mock_edition_solr_query):
        """work_key + language + ebook_access + has_fulltext each land as their own fq (AND across fields)."""
        response = fastapi_client.get("/search/editions.json?work_key=/works/OL82536W&language=eng&ebook_access=public&has_fulltext=true")
        assert response.status_code == 200
        fqs = self._extra_fqs(mock_edition_solr_query)
        assert 'work_key:"OL82536W"' in fqs
        assert 'language:("eng")' in fqs
        assert 'ebook_access:("public")' in fqs
        assert "has_fulltext:true" in fqs

    def test_no_filters_means_no_fq(self, fastapi_client, mock_edition_solr_query):
        response = fastapi_client.get("/search/editions.json?q=test")
        assert response.status_code == 200
        assert self._extra_fqs(mock_edition_solr_query) == []

    def test_language_value_is_escaped(self, fastapi_client, mock_edition_solr_query):
        """A quote in a language value is escaped, not injected raw into Solr."""
        response = fastapi_client.get('/search/editions.json?language=en"g')
        assert response.status_code == 200
        assert 'language:("en\\"g")' in self._extra_fqs(mock_edition_solr_query)

    def test_backslash_in_language_is_escaped(self, fastapi_client, mock_edition_solr_query):
        """A backslash in a language value is doubled so it can't escape the quote."""
        response = fastapi_client.get("/search/editions.json?language=a\\b")
        assert response.status_code == 200
        assert 'language:("a\\\\b")' in self._extra_fqs(mock_edition_solr_query)

    def test_blank_language_values_are_ignored(self, fastapi_client, mock_edition_solr_query):
        """Empty/whitespace language values must not become language:("") (which matches nothing)."""
        response = fastapi_client.get("/search/editions.json?language=&language=+&language=eng")
        assert response.status_code == 200
        fqs = self._extra_fqs(mock_edition_solr_query)
        assert 'language:("eng")' in fqs
        assert not any('""' in fq for fq in fqs)

    def test_only_blank_language_means_no_fq(self, fastapi_client, mock_edition_solr_query):
        """A lone empty language param is ignored, not turned into a zero-result filter."""
        response = fastapi_client.get("/search/editions.json?language=")
        assert response.status_code == 200
        assert self._extra_fqs(mock_edition_solr_query) == []

    def test_padded_language_value_is_stripped(self, fastapi_client, mock_edition_solr_query):
        """A padded code (' eng ') is trimmed, not passed through as a zero-result filter."""
        response = fastapi_client.get("/search/editions.json?language=+eng+")
        assert response.status_code == 200
        assert 'language:("eng")' in self._extra_fqs(mock_edition_solr_query)

    def test_filter_params_in_openapi_spec(self, fastapi_client):
        response = fastapi_client.get("/openapi.json")
        assert response.status_code == 200
        params = {p["name"] for p in response.json()["paths"]["/search/editions.json"]["get"]["parameters"]}
        assert {"language", "ebook_access", "has_fulltext"} <= params


def _edition_solr_response(docs):
    """Build a mock edition-search SearchResponse wrapping the given docs."""
    return SearchResponse(
        facet_counts=None,
        sort="",
        docs=docs,
        num_found=len(docs),
        raw_resp={"response": {"numFound": len(docs), "numFoundExact": True, "start": 0, "docs": docs}},
        solr_select="mock",
    )


def _availability_hydrator(availability_by_key):
    """An async stand-in for add_availability_async: attaches a canned availability
    block to each doc by its key, mirroring the real `item['availability'] = ...`."""

    async def _hydrate(docs, mode="identifier"):
        for doc in docs:
            doc["availability"] = availability_by_key.get(doc["key"])
        return docs

    return _hydrate


class TestEditionSearchHydration:
    """#14789 — live availability + pricing hydration and the `availability` filter.

    These exercise the hydration path (availability service + acquisitions), which is
    deliberately NOT in Solr. run_solr_query_async is mocked via mock_edition_solr_query;
    availability/acquisitions are mocked at the module boundary.
    """

    def test_default_response_skips_availability_hydration(self, fastapi_client, mock_edition_solr_query):
        """No availability field and availability=all -> the service is never called (default stays a pure Solr read)."""
        with patch("openlibrary.fastapi.search.add_availability_async", new_callable=AsyncMock) as mock_avail:
            response = fastapi_client.get("/search/editions.json?q=test")
        assert response.status_code == 200
        mock_avail.assert_not_called()

    def test_availability_field_hydrates_and_returns_block(self, fastapi_client, mock_edition_solr_query):
        mock_edition_solr_query.return_value = _edition_solr_response([{"key": "/books/OL1M", "ebook_access": "borrowable", "ia": ["id1"]}])
        avail = {"/books/OL1M": {"status": "borrow_available", "available_to_borrow": True}}
        with patch("openlibrary.fastapi.search.add_availability_async", new=AsyncMock(side_effect=_availability_hydrator(avail))) as mock_avail:
            response = fastapi_client.get("/search/editions.json?fields=key,availability")
        assert response.status_code == 200
        mock_avail.assert_called_once()
        doc = response.json()["docs"][0]
        assert doc["availability"]["available_to_borrow"] is True

    def test_availability_request_injects_source_fields_into_solr(self, fastapi_client, mock_edition_solr_query):
        """Availability is computed from `ia`/`ebook_access`, so they must reach Solr even if unrequested."""
        with patch("openlibrary.fastapi.search.add_availability_async", new=AsyncMock(side_effect=_availability_hydrator({}))):
            response = fastapi_client.get("/search/editions.json?fields=key,availability")
        assert response.status_code == 200
        solr_fields = mock_edition_solr_query.call_args[1].get("fields")
        assert "ia" in solr_fields
        assert "ebook_access" in solr_fields
        assert "availability" not in solr_fields  # a pseudo-field, never sent to Solr

    def test_injected_source_fields_stripped_from_response(self, fastapi_client, mock_edition_solr_query):
        """ia/ebook_access, injected only to compute availability, don't leak into the response when unrequested."""
        mock_edition_solr_query.return_value = _edition_solr_response([{"key": "/books/OL1M", "ebook_access": "public", "ia": ["id1"]}])
        with patch("openlibrary.fastapi.search.add_availability_async", new=AsyncMock(side_effect=_availability_hydrator({"/books/OL1M": {"status": "open"}}))):
            response = fastapi_client.get("/search/editions.json?fields=key,availability")
        doc = response.json()["docs"][0]
        assert "availability" in doc
        assert "ia" not in doc
        assert "ebook_access" not in doc

    def test_requested_source_field_is_kept(self, fastapi_client, mock_edition_solr_query):
        """When the caller asks for ebook_access explicitly, it stays in the response."""
        mock_edition_solr_query.return_value = _edition_solr_response([{"key": "/books/OL1M", "ebook_access": "public", "ia": ["id1"]}])
        with patch("openlibrary.fastapi.search.add_availability_async", new=AsyncMock(side_effect=_availability_hydrator({"/books/OL1M": {"status": "open"}}))):
            response = fastapi_client.get("/search/editions.json?fields=key,ebook_access,availability")
        doc = response.json()["docs"][0]
        assert doc["ebook_access"] == "public"

    def test_availability_filter_borrowable_drops_non_borrowable(self, fastapi_client, mock_edition_solr_query):
        mock_edition_solr_query.return_value = _edition_solr_response(
            [
                {"key": "/books/OL1M", "ebook_access": "borrowable", "ia": ["id1"]},
                {"key": "/books/OL2M", "ebook_access": "borrowable", "ia": ["id2"]},
            ]
        )
        avail = {
            "/books/OL1M": {"status": "borrow_available", "available_to_borrow": True, "is_lendable": True},
            "/books/OL2M": {"status": "borrow_unavailable", "available_to_borrow": False, "available_to_waitlist": True, "is_lendable": True},
        }
        with patch("openlibrary.fastapi.search.add_availability_async", new=AsyncMock(side_effect=_availability_hydrator(avail))):
            response = fastapi_client.get("/search/editions.json?availability=borrowable")
        data = response.json()
        docs = data["docs"]
        assert [doc["key"] for doc in docs] == ["/books/OL1M"]
        assert "availability" not in docs[0]  # not requested as a field, only used to filter
        # numFound stays the PRE-filter Solr count (v1 filters the page post-hydration;
        # paging caveat documented on the `availability` param). Guards against a later
        # change silently recomputing numFound from the filtered page.
        assert data["num_found"] == 2
        assert data["numFound"] == 2

    def test_availability_filter_open(self, fastapi_client, mock_edition_solr_query):
        mock_edition_solr_query.return_value = _edition_solr_response(
            [
                {"key": "/books/OL1M", "ebook_access": "public", "ia": ["id1"]},
                {"key": "/books/OL2M", "ebook_access": "borrowable", "ia": ["id2"]},
            ]
        )
        avail = {
            "/books/OL1M": {"status": "open"},
            "/books/OL2M": {"status": "borrow_available", "available_to_borrow": True},
        }
        with patch("openlibrary.fastapi.search.add_availability_async", new=AsyncMock(side_effect=_availability_hydrator(avail))):
            response = fastapi_client.get("/search/editions.json?availability=open")
        assert [doc["key"] for doc in response.json()["docs"]] == ["/books/OL1M"]

    def test_availability_filter_forces_hydration_without_field(self, fastapi_client, mock_edition_solr_query):
        mock_edition_solr_query.return_value = _edition_solr_response([{"key": "/books/OL1M", "ebook_access": "public", "ia": ["id1"]}])
        with patch(
            "openlibrary.fastapi.search.add_availability_async", new=AsyncMock(side_effect=_availability_hydrator({"/books/OL1M": {"status": "open"}}))
        ) as mock_avail:
            response = fastapi_client.get("/search/editions.json?availability=open&fields=key")
        assert response.status_code == 200
        mock_avail.assert_called_once()

    def test_availability_all_is_no_filter(self, fastapi_client, mock_edition_solr_query):
        """availability=all leaves results untouched and does not hydrate."""
        with patch("openlibrary.fastapi.search.add_availability_async", new_callable=AsyncMock) as mock_avail:
            response = fastapi_client.get("/search/editions.json?availability=all")
        assert response.status_code == 200
        mock_avail.assert_not_called()

    def test_invalid_availability_value_is_422(self, fastapi_client, mock_edition_solr_query):
        response = fastapi_client.get("/search/editions.json?availability=bogus")
        assert response.status_code == 422

    def test_hydration_over_limit_is_422(self, fastapi_client, mock_edition_solr_query):
        """A huge limit + hydration (blocking per-page pass) is rejected, not served."""
        over = HYDRATION_MAX_LIMIT + 1
        # price field -> acquisitions hydration
        assert fastapi_client.get(f"/search/editions.json?fields=key,price&limit={over}").status_code == 422
        # availability field -> availability hydration
        assert fastapi_client.get(f"/search/editions.json?fields=key,availability&limit={over}").status_code == 422
        # availability filter (no hydration field) -> still hydrates to filter
        assert fastapi_client.get(f"/search/editions.json?availability=borrowable&limit={over}").status_code == 422

    def test_hydration_at_limit_cap_is_allowed(self, fastapi_client, mock_edition_solr_query):
        """Exactly at the cap is fine (boundary)."""
        with patch("openlibrary.fastapi.search.add_availability_async", new=AsyncMock(side_effect=_availability_hydrator({}))):
            response = fastapi_client.get(f"/search/editions.json?fields=key,availability&limit={HYDRATION_MAX_LIMIT}")
        assert response.status_code == 200

    def test_large_limit_without_hydration_is_allowed(self, fastapi_client, mock_edition_solr_query):
        """Pure-Solr reads stay unbounded -- the cap only guards the blocking hydration path."""
        with patch("openlibrary.fastapi.search.add_availability_async", new_callable=AsyncMock) as mock_avail:
            response = fastapi_client.get(f"/search/editions.json?fields=key,title&limit={HYDRATION_MAX_LIMIT + 500}")
        assert response.status_code == 200
        mock_avail.assert_not_called()

    def test_price_field_fetches_editions_and_flattens_price(self, fastapi_client, mock_edition_solr_query):
        mock_edition_solr_query.return_value = _edition_solr_response([{"key": "/books/OL1M", "ebook_access": "no_ebook"}])
        acquisitions = [
            Acquisition(access="borrow", format="web", price=None, url="https://archive.org/details/x", provider_name="ia"),
            Acquisition(access="buy", format="web", price="5.00 USD", url="https://example.com/buy", provider_name="betterworldbooks"),
        ]
        fake_site = MagicMock()
        fake_site.get.return_value.get_many.return_value = [MagicMock(key="/books/OL1M", type=MagicMock(key="/type/edition"))]
        with (
            patch("openlibrary.fastapi.search.site", fake_site),
            patch("openlibrary.fastapi.search.get_acquisitions", return_value=acquisitions),
        ):
            response = fastapi_client.get("/search/editions.json?fields=key,price")
        doc = response.json()["docs"][0]
        assert doc["price"] == "5.00 USD"
        assert "acquisitions" not in doc  # only price was requested

    def test_price_only_request_injects_source_fields(self, fastapi_client, mock_edition_solr_query):
        """Regression: a price-only request must still inject ia/ebook_access so IA acquisitions resolve."""
        fake_site = MagicMock()
        fake_site.get.return_value.get_many.return_value = [MagicMock(key="/books/OL1M", type=MagicMock(key="/type/edition"))]
        with (
            patch("openlibrary.fastapi.search.site", fake_site),
            patch("openlibrary.fastapi.search.get_acquisitions", return_value=[]),
        ):
            response = fastapi_client.get("/search/editions.json?fields=key,price")
        assert response.status_code == 200
        solr_fields = mock_edition_solr_query.call_args[1].get("fields")
        assert "ia" in solr_fields
        assert "ebook_access" in solr_fields

    def test_acquisitions_request_without_key_still_injects_key(self, fastapi_client, mock_edition_solr_query):
        """Regression: `fields=title,price` omits key, but acquisitions are fetched BY key.

        Solr sets `fl` to exactly the field list (no auto uniqueKey), so key must be
        injected or _attach_acquisitions gets an empty key list and silently nulls price.
        """
        mock_edition_solr_query.return_value = _edition_solr_response([{"key": "/books/OL1M", "title": "T", "ebook_access": "no_ebook"}])
        acquisitions = [Acquisition(access="buy", format="web", price="9.99 USD", url="https://example.com/buy", provider_name="bwb")]
        fake_site = MagicMock()
        fake_site.get.return_value.get_many.return_value = [MagicMock(key="/books/OL1M", type=MagicMock(key="/type/edition"))]
        with (
            patch("openlibrary.fastapi.search.site", fake_site),
            patch("openlibrary.fastapi.search.get_acquisitions", return_value=acquisitions),
        ):
            response = fastapi_client.get("/search/editions.json?fields=title,price")
        assert response.status_code == 200
        assert "key" in mock_edition_solr_query.call_args[1].get("fields")
        # get_many was actually called with the key (the bug was it getting []).
        fake_site.get.return_value.get_many.assert_called_once_with(["/books/OL1M"])
        doc = response.json()["docs"][0]
        assert doc["price"] == "9.99 USD"
        assert "key" not in doc  # injected only to drive hydration, not requested

    def test_redirect_thing_is_skipped_in_acquisitions(self, fastapi_client, mock_edition_solr_query):
        """Regression: get_many returning a non-edition (redirect) Thing must not flow into get_acquisitions."""
        mock_edition_solr_query.return_value = _edition_solr_response(
            [{"key": "/books/OL1M", "ebook_access": "public"}, {"key": "/books/OL2M", "ebook_access": "public"}]
        )
        fake_site = MagicMock()
        fake_site.get.return_value.get_many.return_value = [
            MagicMock(key="/books/OL1M", type=MagicMock(key="/type/edition")),
            MagicMock(key="/books/OL2M", type=MagicMock(key="/type/redirect")),
        ]
        acquisitions = [Acquisition(access="open-access", format="web", price=None, url="https://archive.org/details/x", provider_name="ia")]
        with (
            patch("openlibrary.fastapi.search.site", fake_site),
            patch("openlibrary.fastapi.search.get_acquisitions", return_value=acquisitions) as mock_get_acq,
        ):
            response = fastapi_client.get("/search/editions.json?fields=key,acquisitions")
        docs = {doc["key"]: doc for doc in response.json()["docs"]}
        assert docs["/books/OL1M"]["acquisitions"]  # real edition -> acquisitions attached
        assert docs["/books/OL2M"]["acquisitions"] == []  # redirect -> no edition -> empty
        # get_acquisitions is only ever called for the real edition, never the redirect.
        assert mock_get_acq.call_count == 1

    def test_acquisitions_field_returns_list(self, fastapi_client, mock_edition_solr_query):
        mock_edition_solr_query.return_value = _edition_solr_response([{"key": "/books/OL1M", "ebook_access": "public"}])
        acquisitions = [Acquisition(access="open-access", format="web", price=None, url="https://archive.org/details/x", provider_name="ia")]
        fake_site = MagicMock()
        fake_site.get.return_value.get_many.return_value = [MagicMock(key="/books/OL1M", type=MagicMock(key="/type/edition"))]
        with (
            patch("openlibrary.fastapi.search.site", fake_site),
            patch("openlibrary.fastapi.search.get_acquisitions", return_value=acquisitions),
        ):
            response = fastapi_client.get("/search/editions.json?fields=key,acquisitions")
        doc = response.json()["docs"][0]
        assert isinstance(doc["acquisitions"], list)
        assert doc["acquisitions"][0]["url"] == "https://archive.org/details/x"
        assert doc["acquisitions"][0]["access"] == "open-access"
        assert "price" not in doc

    def test_price_is_none_when_no_priced_acquisition(self, fastapi_client, mock_edition_solr_query):
        mock_edition_solr_query.return_value = _edition_solr_response([{"key": "/books/OL1M", "ebook_access": "public"}])
        acquisitions = [Acquisition(access="open-access", format="web", price=None, url="https://archive.org/details/x", provider_name="ia")]
        fake_site = MagicMock()
        fake_site.get.return_value.get_many.return_value = [MagicMock(key="/books/OL1M", type=MagicMock(key="/type/edition"))]
        with (
            patch("openlibrary.fastapi.search.site", fake_site),
            patch("openlibrary.fastapi.search.get_acquisitions", return_value=acquisitions),
        ):
            response = fastapi_client.get("/search/editions.json?fields=key,price")
        assert response.json()["docs"][0]["price"] is None

    def test_no_acquisitions_request_skips_edition_fetch(self, fastapi_client, mock_edition_solr_query):
        fake_site = MagicMock()
        with patch("openlibrary.fastapi.search.site", fake_site):
            response = fastapi_client.get("/search/editions.json?q=test")
        assert response.status_code == 200
        fake_site.get.return_value.get_many.assert_not_called()

    def test_availability_param_in_openapi_spec(self, fastapi_client):
        response = fastapi_client.get("/openapi.json")
        params = {p["name"] for p in response.json()["paths"]["/search/editions.json"]["get"]["parameters"]}
        assert "availability" in params


@pytest.mark.parametrize(
    ("availability", "wanted", "expected"),
    [
        # all / empty
        ({"status": "open"}, "all", True),
        (None, "all", True),
        (None, "open", False),
        ({}, "borrowable", False),
        # open mirrors get_lending_state: is_readable OR status=="open"
        ({"status": "open"}, "open", True),
        ({"is_readable": True, "status": "borrow_available"}, "open", True),
        ({"status": "borrow_available", "available_to_borrow": True, "is_lendable": True}, "open", False),
        # borrowable mirrors get_lending_state: is_lendable AND (available_to_borrow OR available_to_browse)
        ({"is_lendable": True, "available_to_borrow": True, "status": "borrow_available"}, "borrowable", True),
        ({"is_lendable": True, "available_to_browse": True, "available_to_borrow": False}, "borrowable", True),
        ({"available_to_borrow": True}, "borrowable", False),  # not is_lendable -> excluded (canonical guard)
        ({"is_lendable": True, "available_to_borrow": False, "available_to_waitlist": True, "status": "borrow_unavailable"}, "borrowable", False),
        # readable is the union of open and borrowable
        ({"status": "open"}, "readable", True),
        ({"is_lendable": True, "available_to_browse": True, "available_to_borrow": False}, "readable", True),
        ({"is_readable": True}, "readable", True),
        ({"status": "borrow_unavailable", "is_lendable": True, "available_to_borrow": False}, "readable", False),
    ],
)
def test_availability_matches(availability, wanted, expected):
    assert _availability_matches(availability, wanted) is expected


class TestSearchListsEndpoint:
    """Tests for /search/lists.json.

    The legacy response shape resolves list documents through the request-scoped
    site. These cover that path, which had no test coverage before.
    """

    @staticmethod
    def _solr_response(*keys):
        return SearchResponse(
            facet_counts={},
            sort="",
            docs=[{"key": key} for key in keys],
            num_found=len(keys),
            solr_select="",
            raw_resp={"response": {"start": 0}},
        )

    def test_legacy_shape_resolves_lists_via_request_scoped_site(self, fastapi_client):
        """The old shape must read the request's own site, not a module-level one."""
        preview = {"url": "/people/jane/lists/OL1L", "full_url": "https://openlibrary.org/people/jane/lists/OL1L"}
        current_site = MagicMock()
        current_site.get_many.return_value = [MagicMock(preview=lambda: preview)]

        with (
            patch("openlibrary.fastapi.search.run_solr_query_async", autospec=True) as mock_solr,
            patch("openlibrary.fastapi.search.site") as mock_site_context,
        ):
            mock_solr.return_value = self._solr_response("/people/jane/lists/OL1L")
            mock_site_context.get.return_value = current_site

            response = fastapi_client.get("/search/lists.json?q=dogs")

        assert response.status_code == 200
        assert response.json() == {"start": 0, "docs": [preview]}
        mock_site_context.get.assert_called_once_with()
        current_site.get_many.assert_called_once_with(["/people/jane/lists/OL1L"])

    def test_next_api_shape_does_not_resolve_lists(self, fastapi_client):
        """`api=next` returns raw solr docs and must not touch the site at all."""
        with (
            patch("openlibrary.fastapi.search.run_solr_query_async", autospec=True) as mock_solr,
            patch("openlibrary.fastapi.search.site") as mock_site_context,
        ):
            mock_solr.return_value = self._solr_response("/people/jane/lists/OL1L")

            response = fastapi_client.get("/search/lists.json?q=dogs&api=next")

        assert response.status_code == 200
        data = response.json()
        assert data["docs"] == [{"key": "/people/jane/lists/OL1L"}]
        assert data["num_found"] == 1
        mock_site_context.get.assert_not_called()


def _raw_solr_response(docs):
    return SearchResponse(
        facet_counts={},
        sort="",
        docs=docs,
        num_found=len(docs),
        solr_select="",
        raw_resp={"response": {"numFound": len(docs), "start": 0, "docs": docs}},
    )


def test_subject_search_passes_query_and_pagination(fastapi_client, mock_run_solr_query_async):
    mock_run_solr_query_async.return_value = _raw_solr_response([{"key": "/subjects/fantasy", "name": "Fantasy", "work_count": 7}])

    response = fastapi_client.get("/search/subjects.json", params={"q": "fantasy", "limit": 5, "page": 2})

    assert response.status_code == 200
    assert response.json()["docs"] == [{"key": "/subjects/fantasy", "name": "Fantasy", "work_count": 7, "type": "subject", "count": 7}]
    args, kwargs = mock_run_solr_query_async.call_args
    assert args[1] == {"q": "fantasy"}
    assert (kwargs["rows"], kwargs["page"], kwargs["offset"]) == (5, 2, None)


def test_subject_search_offset_overrides_page(fastapi_client, mock_run_solr_query_async):
    mock_run_solr_query_async.return_value = _raw_solr_response([])

    assert fastapi_client.get("/search/subjects.json", params={"offset": 40, "page": 3}).status_code == 200
    _, kwargs = mock_run_solr_query_async.call_args
    assert (kwargs["rows"], kwargs["page"], kwargs["offset"]) == (100, None, 40)


def test_author_search_passes_query_and_options(fastapi_client, mock_run_solr_query_async):
    mock_run_solr_query_async.return_value = _raw_solr_response([{"key": "/authors/OL26320A", "name": "J.R.R. Tolkien"}])

    response = fastapi_client.get("/search/authors.json", params={"q": "tolkien", "limit": 3, "fields": "key,name", "sort": "work_count desc"})

    assert response.status_code == 200
    assert response.json()["docs"] == [{"key": "OL26320A", "name": "J.R.R. Tolkien"}]
    args, kwargs = mock_run_solr_query_async.call_args
    assert args[1] == {"q": "tolkien"}
    assert (kwargs["rows"], kwargs["page"], kwargs["fields"], kwargs["sort"]) == (3, 1, "key,name", "work_count desc")


def test_author_search_rejects_a_bad_limit(fastapi_client, mock_run_solr_query_async):
    assert fastapi_client.get("/search/authors.json", params={"limit": -1}).status_code == 422


@pytest.mark.parametrize("path", ["/search/subjects.json", "/search/authors.json", "/search/lists.json", "/search/lists.json?api=next"])
def test_json_search_is_unavailable_when_solr_fails(fastapi_client, mock_run_solr_query_async, path):
    """These subscript raw_resp; a failed query must be a 503, not a crash on None."""
    mock_run_solr_query_async.return_value = SearchResponse.from_solr_result({"error": {"msg": "boom"}}, "", "", 0.0)

    response = fastapi_client.get(path)

    assert response.status_code == 503
