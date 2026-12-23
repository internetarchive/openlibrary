"""Tests for GET /partials/WorkEditionsTable.json — lazy editions table pagination and search."""

from unittest.mock import patch

import pytest

from openlibrary.core import lending
from openlibrary.plugins.upstream import models as upstream_models
from openlibrary.plugins.worksearch.code import SolrWorkEditionsResult
from openlibrary.utils.request_context import site as req_site
from openlibrary.utils.solr import SolrUnavailableError

URL = "/partials/WorkEditionsTable.json"


class TestWorkEditionsTablePartial:
    def test_renders_rows_preserving_solr_order_and_highlights_selected_edition(self, fastapi_client, mock_site, monkeypatch, request_context_fixture):
        request_context_fixture(lang="en")
        upstream_models.setup()
        mock_site.quicksave("/works/OL1W", "/type/work", title="Test Work", edition_count=50)
        mock_site.quicksave(
            "/books/OL1M",
            "/type/edition",
            title="Newer Selected Edition",
            works=[{"key": "/works/OL1W"}],
            publish_date="2020",
            publishers=["Bloomsbury"],
            isbn_10=["0123456789"],
            ocaid="ia1",
        )
        mock_site.quicksave(
            "/books/OL2M",
            "/type/edition",
            title="Older Edition",
            subtitle="Illustrated",
            works=[{"key": "/works/OL1W"}],
            publish_date="2001",
            publishers=["Scholastic"],
            edition_name="1st ed.",
            contributors=[{"name": "Translator <One>", "role": "Translator"}],
        )

        # Return older edition before newer (e.g., sort="old"), then ensure hydration preserves that order.
        result = SolrWorkEditionsResult(keys=["/books/OL2M", "/books/OL1M"], num_found=50)
        monkeypatch.setattr(lending, "get_availability", lambda kind, ids: {i: {"status": "open", "identifier": i, "is_readable": True} for i in ids})

        token = req_site.set(mock_site)
        try:
            with patch("openlibrary.plugins.openlibrary.partials.query_solr_editions_for_work", return_value=result) as mock_query:
                response = fastapi_client.get(
                    URL,
                    params={
                        "work_id": "OL1W",
                        "q": "2001",
                        "offset": 10,
                        "limit": 2,
                        "ebooks_only": False,
                        "sort": "old",
                        "selected_edition": "OL1M",
                        "redirect_to": "https://evil.example/phish",
                    },
                )
        finally:
            req_site.reset(token)

        assert response.status_code == 200
        payload = response.json()
        assert payload["num_found"] == 50
        html = payload["rows"]
        # Solr key order preserved even though OL1M is newer than OL2M
        assert html.index("/books/OL2M") < html.index("/books/OL1M")
        assert '<tr class="highlight">' in html
        assert "Translator &lt;One&gt;" in html
        assert "9780123456786" in html
        assert "evil.example" not in html
        mock_query.assert_called_once_with(
            "/works/OL1W",
            q="2001",
            ebooks_only=False,
            offset=10,
            limit=2,
            sort="old",
        )

    def test_empty_solr_result_skips_infobase_and_lending_lookups(self, fastapi_client):
        result = SolrWorkEditionsResult(keys=[], num_found=0)
        with (
            patch("openlibrary.plugins.openlibrary.partials.query_solr_editions_for_work", return_value=result),
            patch("openlibrary.plugins.openlibrary.partials.hydrate_editions") as mock_hydrate,
        ):
            response = fastapi_client.get(URL, params={"work_id": "OL1W", "q": "nothing"})

        assert response.status_code == 200
        assert response.json() == {"rows": "", "num_found": 0}
        mock_hydrate.assert_not_called()

    def test_returns_503_when_solr_is_unavailable(self, fastapi_client):
        with patch("openlibrary.plugins.openlibrary.partials.query_solr_editions_for_work", side_effect=SolrUnavailableError("down")):
            response = fastapi_client.get(URL, params={"work_id": "OL1W"})

        assert response.status_code == 503

    @pytest.mark.parametrize(
        "params",
        [
            {"work_id": "OL1M"},
            {"work_id": "OL1W", "limit": 0},
            {"work_id": "OL1W", "limit": 101},
            {"work_id": "OL1W", "offset": -1},
            {"work_id": "OL1W", "sort": "invalid_sort"},
            {"work_id": "OL1W", "selected_edition": "OL1W"},
        ],
    )
    def test_rejects_invalid_query_parameters(self, fastapi_client, params):
        response = fastapi_client.get(URL, params=params)
        assert response.status_code == 422
